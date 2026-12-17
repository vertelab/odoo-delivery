# -*- coding: utf-8 -*-
##############################################################################
#
#    OpenERP, Open Source Management Solution, third party addon
#    Copyright (C) 2026- Vertel AB (<http://vertel.se>).
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Affero General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Affero General Public License for more details.
#
#    You should have received a copy of the GNU Affero General Public License
#    along with this program. If not, see <http://www.gnu.org/licenses/>.
#
##############################################################################
"""nShift Go Delivery Options + Zones → ``delivery.price.rule``.

The sync mirrors the delivery options of one nShift account onto the price
rules of one carrier:

    GET /v1/delivery-options            -> the option list
    GET /v1/delivery-options/zones      -> the zones (country lists)

and writes one ``delivery.price.rule`` per enabled delivery option, tracked by
``nshift_option_id`` so a second run updates the same row instead of creating
a duplicate. The rich part of an option — its conditions — is written as
``grid.condition`` rows through ``grid.category.sync_rule_conditions()``
(design.md D3), so the conditions are evaluated by the carrier-independent
layer and not by nShift-specific code.

Prices (design.md D4): a ``delivery.price.rule`` is a linear price
``list_base_price + list_price * variable_factor``. nShift's option price is
one amount, so it becomes ``list_base_price`` with ``list_price = 0``. When
``carrierRate.enabled`` is true the real price is decided by the carrier at
booking time and nShift only gives a ``fallbackPrice``: that fallback becomes
the rule's ``list_base_price`` (``list_price = 0``), exactly as D4 says.

Odoo selects the **first** matching rule (first-match-wins). A rule that cannot
be reached because an earlier rule always matches it is reported in the sync
summary as shadowed, together with the rule that shadows it.
"""

import logging

from odoo import _, api, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

#: The nShift condition parameters the sync maps onto the generic condition
#: layer. Anything else in a nShift condition payload is ignored — a parameter
#: the layering cannot evaluate would silently never match.
NSHIFT_CONDITION_PARAMETERS = frozenset([
    'WEIGHT', 'ALL_PARCEL_WEIGHT', 'ANY_PARCEL_WEIGHT', 'PRICE',
    'PARCEL_QUANTITY', 'TO_COUNTRY', 'FROM_COUNTRY',
])

#: nShift comparator -> grid.condition operator. nShift Go sends the
#: ``comparator`` as one of these strings on a condition.
NSHIFT_COMPARATORS = {
    '==': '==',
    '=': '==',
    'EQ': '==',
    '!=': '!=',
    'NE': '!=',
    '<': '<',
    'LT': '<',
    '<=': '<=',
    'LE': '<=',
    '>': '>',
    'GT': '>',
    '>=': '>=',
    'GE': '>=',
    'IN': '==',
}

#: Unit factors from nShift's units to the delivery grid's units. nShift sends
#: weights in kg, lengths in cm and prices in the account currency; the
#: generic condition layer evaluates against the delivery's own numbers
#: (``delivery.carrier._get_condition_context()``), so the conversion happens
#: here and is the one place to change if a deployment counts differently.
NSHIFT_WEIGHT_UNIT_FACTOR = 1.0   # kg -> kg
NSHIFT_LENGTH_UNIT_FACTOR = 1.0   # cm -> cm

#: The built-in criterion of a synced rule. nShift options do not map onto
#: Odoo's single criterion (``variable`` / ``operator`` / ``max_value``), so
#: the rule's built-in half is the broadest possible: ``weight >= 0`` matches
#: every delivery and the matching is left to the ``grid.condition`` rows.
DEFAULT_RULE_CRITERION = {
    'variable': 'weight',
    'operator': '>=',
    'max_value': 0.0,
    'variable_factor': 'weight',
}

#: The rule field that tracks the nShift delivery option. nShift's ids are
#: UUID strings, so this is a Char and not a Many2one.
NSHIFT_OPTION_ID_FIELD = 'nshift_option_id'

#: The rule's position in the first-match-wins walk: an nShift option's
#: ``sequence``/``order`` when nShift sends one, otherwise this default.
DEFAULT_RULE_SEQUENCE = 10


class NshiftPriceSync(models.AbstractModel):
    _name = 'nshift.price.sync'
    _description = 'nShift Go Price Sync'

    # ------------------------------------------------------------------
    # Entry points (task 5.5)
    # ------------------------------------------------------------------
    @api.model
    def sync_carrier(self, carrier):
        """Sync one carrier's price rules from nShift Delivery Options.

        Returns a summary dict::

            {'carrier_id': int, 'carrier_name': str,
             'created': int, 'updated': int, 'deleted': int, 'skipped': int,
             'shadowed': [{'rule': str, 'by': str}],
             'ok': bool, 'message': str}
        """
        carrier.ensure_one()
        if not carrier.is_nshift:
            raise UserError(_(
                "Delivery method %s is not an nShift Go method "
                "(the nShift Go flag is off)." % carrier.name
            ))
        options, zones = self._nshift_fetch_options(carrier)
        return self._nshift_sync_carrier_rules(carrier, options, zones)

    @api.model
    def sync_all_carriers(self):
        """Run the sync for every nShift carrier — the cron's entry point."""
        summaries = []
        for carrier in self.env['delivery.carrier'].search([('is_nshift', '=', True)]):
            try:
                summaries.append(self.sync_carrier(carrier))
            except UserError as exc:
                # One broken carrier must not stop the others.
                summary = {
                    'carrier_id': carrier.id,
                    'carrier_name': carrier.name,
                    'created': 0, 'updated': 0, 'deleted': 0, 'skipped': 0,
                    'shadowed': [], 'ok': False,
                }
                summary['message'] = str(exc)
                summaries.append(summary)
        return summaries

    # ------------------------------------------------------------------
    # API — the seam tests mock (rule 3: no real HTTP in tests)
    # ------------------------------------------------------------------
    @api.model
    def _nshift_fetch_options(self, carrier):
        """Fetch the delivery options and the zones from nShift Go.

        Returns ``(options, zones)`` as the API answered: ``options`` is the
        list of delivery options, ``zones`` the list of zones.
        """
        api_model = self.env['nshift.api']
        options = api_model._nshift_get_delivery_options(
            carrier_definition_id=carrier.nshift_carrier_definition_id,
            service_definition_id=carrier.nshift_service_definition_id,
        )
        zones = api_model._nshift_get_delivery_option_zones()
        return options, zones

    # ------------------------------------------------------------------
    # The sync
    # ------------------------------------------------------------------
    @api.model
    def _nshift_sync_carrier_rules(self, carrier, options, zones):
        """Write the options as ``delivery.price.rule`` rows on ``carrier``.

        One option maps to one rule (``nshift_option_id`` is the tracking
        key). A rule for an option that is gone from nShift is removed; a
        disabled option creates no rule and an existing rule for it is removed
        too — an inactive option must not price a delivery.
        """
        zone_countries = self._zones_by_id(zones)
        rules_by_option = {
            rule.nshift_option_id: rule
            for rule in carrier.price_rule_ids.filtered('nshift_option_id')
        }
        created = updated = deleted = skipped = 0
        for option in options:
            option_id = self._option_id(option)
            if not option_id:
                continue
            wanted_conditions = self._conditions_from_option(option, zone_countries)
            if not self._option_enabled(option):
                skipped += 1
                rule = rules_by_option.pop(option_id, None)
                if rule:
                    rule.unlink()
                    deleted += 1
                continue
            rule = rules_by_option.pop(option_id, None)
            values = self._rule_values_from_option(option, zone_countries)
            values['carrier_id'] = carrier.id
            values[NSHIFT_OPTION_ID_FIELD] = option_id
            if rule:
                rule.write(values)
                updated += 1
            else:
                rule = self.env['delivery.price.rule'].create(values)
                created += 1
            self.env['grid.category'].sync_rule_conditions(
                rule, wanted_conditions)
        # Options that vanished from nShift: drop their rules.
        for rule in rules_by_option.values():
            rule.unlink()
            deleted += 1
        shadowed = self._shadowed_rules(carrier)
        summary = {
            'carrier_id': carrier.id,
            'carrier_name': carrier.name,
            'created': created,
            'updated': updated,
            'deleted': deleted,
            'skipped': skipped,
            'shadowed': shadowed,
            'ok': True,
        }
        summary['message'] = self._summary_message(summary)
        return summary

    # ------------------------------------------------------------------
    # Option → rule values (tasks 5.1, 5.4)
    # ------------------------------------------------------------------
    @api.model
    def _rule_values_from_option(self, option, zone_countries):
        """The ``delivery.price.rule`` values for one delivery option.

        The price follows design.md D4: ``carrierRate.enabled`` uses
        ``fallbackPrice``; otherwise the option's own rate price. Both become
        the rule's ``list_base_price`` with ``list_price = 0`` — Odoo's rule is
        ``base + price * factor`` and nShift has a single amount.
        """
        values = dict(DEFAULT_RULE_CRITERION)
        values.update({
            'sequence': self._option_sequence(option),
            'list_base_price': self._option_price(option),
            'list_price': 0.0,
            'nshift_option_name': self._option_name(option),
        })
        price_note = self._option_price_note(option)
        if price_note:
            values['nshift_price_note'] = price_note
        return values

    def _option_enabled(self, option):
        """A delivery option is active unless ``enabled`` says otherwise."""
        enabled = option.get('enabled')
        return True if enabled is None else bool(enabled)

    def _option_id(self, option):
        return (option.get('id') or option.get('optionId')
                or option.get('deliveryOptionId') or '')

    def _option_name(self, option):
        return option.get('name') or option.get('description') or ''

    def _option_sequence(self, option):
        try:
            return int(option.get('sequence') or option.get('order')
                       or DEFAULT_RULE_SEQUENCE)
        except (TypeError, ValueError):
            return DEFAULT_RULE_SEQUENCE

    def _option_price(self, option):
        """The rule price for an option (design.md D4).

        ``carrierRate.enabled`` true -> ``fallbackPrice``; else the static rate
        price. A missing price is 0.0.
        """
        carrier_rate = option.get('carrierRate') or {}
        if carrier_rate.get('enabled'):
            fallback = carrier_rate.get('fallbackPrice')
            if fallback is None:
                fallback = option.get('fallbackPrice')
            if fallback is not None:
                return self._amount(fallback)
            # No fallbackPrice at all: the option's own rate is all there is to
            # show, and a 0.0 rule would make a live-price option free.
            return self._amount(self._static_rate_amount(option))
        return self._amount(self._static_rate_amount(option))

    def _option_price_note(self, option):
        """Why the rule has the price it has, in words (design.md D4/Risks).

        ``carrierRate.enabled`` means the price in Odoo is a fallback and the
        real price is decided by the carrier at booking; the note says so
        where the person reading the rule sees it.
        """
        carrier_rate = option.get('carrierRate') or {}
        if carrier_rate.get('enabled'):
            return _(
                "Carrier rate enabled: the price is nShift's fallback price. "
                "The real price is decided by the carrier at booking."
            )
        return False

    def _static_rate_amount(self, option):
        """The static amount of an option: ``price``/``amount``/a rate list."""
        for key in ('price', 'amount', 'ratePrice', 'listPrice'):
            value = option.get(key)
            if value is not None:
                return value
        for key in ('rates', 'rate', 'prices'):
            rates = self._as_list(option.get(key))
            if rates:
                first = rates[0]
                return first.get('price') if isinstance(first, dict) else first
        return 0.0

    @api.model
    def _amount(self, value):
        """Read a money value out of the shapes nShift uses (number or dict)."""
        if value is None:
            return 0.0
        if isinstance(value, dict):
            for key in ('amount', 'value', 'price'):
                if value.get(key) is not None:
                    return self._amount(value[key])
            return 0.0
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    # ------------------------------------------------------------------
    # Option → grid.condition triples (task 5.2)
    # ------------------------------------------------------------------
    @api.model
    def _conditions_from_option(self, option, zone_countries):
        """The ``grid.condition`` triples for one nShift delivery option.

        Sources: the option's own ``conditions`` list, each rate's
        ``conditions`` and zone, and the option's own ``zone``/``zones``
        (a zone's country codes become ``TO_COUNTRY == XX``).
        """
        conditions = self._conditions_from_list(option.get('conditions'))
        for rate in self._as_list(option.get('rates')):
            conditions.extend(self._conditions_from_rate(rate, zone_countries))
        for zone_id in self._zone_ids(option):
            for country in zone_countries.get(zone_id, []):
                conditions.append(('TO_COUNTRY', '==', country))
        return self._dedupe_conditions(conditions)

    def _conditions_from_rate(self, rate, zone_countries):
        """Conditions of one rate: its own condition list and its zone."""
        if not isinstance(rate, dict):
            return []
        conditions = self._conditions_from_list(rate.get('conditions'))
        zone_id = rate.get('zoneId') or rate.get('zone')
        if isinstance(zone_id, dict):
            zone_id = zone_id.get('id') or zone_id.get('zoneId')
        for country in zone_countries.get(zone_id, []):
            conditions.append(('TO_COUNTRY', '==', country))
        return conditions

    @api.model
    def _conditions_from_list(self, conditions):
        """Map nShift condition dicts to generic condition triples.

        A condition is ``{'parameter': 'WEIGHT', 'comparator': '>',
        'value': 10}``. A list value (``IN``) becomes one triple per value.
        """
        result = []
        for condition in self._as_list(conditions):
            if isinstance(condition, (tuple, list)):
                parameter = condition[0] if condition else ''
                comparator = condition[1] if len(condition) > 1 else '=='
                value = condition[2] if len(condition) > 2 else None
            elif isinstance(condition, dict):
                parameter = (condition.get('parameter') or condition.get('type')
                             or condition.get('name') or '')
                comparator = (condition.get('comparator') or condition.get('operator')
                              or '==')
                value = condition.get('value')
            else:
                continue
            operator = NSHIFT_COMPARATORS.get(str(comparator), None)
            if operator is None:
                _logger.warning(
                    "nShift: unknown condition comparator %r on %s — skipped.",
                    comparator, parameter)
                continue
            for one_value in self._as_list(value):
                converted = self._convert_condition_value(parameter, one_value)
                if converted is not None:
                    result.append((str(parameter).strip().upper(), operator,
                                   converted))
        return result

    @api.model
    def _convert_condition_value(self, parameter, value):
        """Convert a nShift condition value to the grid.condition value text.

        Units: weights are compared in kg, lengths in cm, prices in the
        account currency and country codes as ISO 3166-1 alpha-2. A parameter
        the condition layer cannot evaluate yields ``None`` (the condition is
        dropped rather than stored as a row that never matches).
        """
        parameter = str(parameter).strip().upper()
        if parameter not in NSHIFT_CONDITION_PARAMETERS:
            _logger.warning(
                "nShift: condition parameter %r has no generic counterpart "
                "— skipped.", parameter)
            return None
        if value is None or isinstance(value, bool):
            return None
        if parameter in ('TO_COUNTRY', 'FROM_COUNTRY'):
            return str(value).strip().upper()
        if parameter == 'PARCEL_QUANTITY':
            try:
                return self._format_number(float(value))
            except (TypeError, ValueError):
                return None
        if parameter in ('WEIGHT', 'ALL_PARCEL_WEIGHT', 'ANY_PARCEL_WEIGHT'):
            try:
                return self._format_number(
                    float(value) * NSHIFT_WEIGHT_UNIT_FACTOR)
            except (TypeError, ValueError):
                return None
        if parameter == 'PRICE':
            try:
                return self._format_number(float(value))
            except (TypeError, ValueError):
                return None
        return None

    @api.model
    def _format_number(self, value):
        """A stable text rendering: 10.0 -> '10', 10.5 -> '10.5'."""
        if float(value).is_integer():
            return str(int(value))
        return ('%.6f' % value).rstrip('0').rstrip('.')

    def _dedupe_conditions(self, conditions):
        seen = set()
        result = []
        for condition in conditions:
            key = (condition[0], condition[1], str(condition[2]))
            if key in seen:
                continue
            seen.add(key)
            result.append(condition)
        return result

    # ------------------------------------------------------------------
    # Zones (task 5.1)
    # ------------------------------------------------------------------
    @api.model
    def _zone_ids(self, option):
        """The zone ids an option refers to (one id or a list)."""
        result = []
        for key in ('zoneId', 'zone', 'zoneIds', 'zones'):
            for one in self._as_list(option.get(key)):
                if isinstance(one, dict):
                    one = one.get('id') or one.get('zoneId')
                if one:
                    result.append(one)
        return result

    @api.model
    def _zones_by_id(self, zones):
        """``{zone id: [country code, ...]}`` from nShift's zone payloads.

        A zone carries its countries either as ``countries`` (codes or
        ``{'countryCode': ..}`` dicts) or as ``countryCodes``.
        """
        result = {}
        for zone in zones or []:
            zone_id = zone.get('id') or zone.get('zoneId')
            if not zone_id:
                continue
            countries = []
            for key in ('countries', 'countryCodes'):
                for entry in self._as_list(zone.get(key)):
                    if isinstance(entry, dict):
                        entry = (entry.get('countryCode') or entry.get('code')
                                 or entry.get('id'))
                    if entry:
                        countries.append(str(entry).strip().upper())
            if countries:
                result.setdefault(zone_id, [])
                for code in countries:
                    if code not in result[zone_id]:
                        result[zone_id].append(code)
        return result

    @api.model
    def _as_list(self, value):
        if value is None:
            return []
        if isinstance(value, list):
            return value
        return [value]

    # ------------------------------------------------------------------
    # Shadowed rules (task 5.5)
    # ------------------------------------------------------------------
    @api.model
    def _shadowed_rules(self, carrier):
        """Rules that first-match-wins can never reach, and the rule shadowing.

        Odoo walks ``price_rule_ids`` in order and stops at the first rule
        whose criterion and conditions hold. A rule is shadowed when an
        *earlier* rule is guaranteed to match everything this rule matches:
        the earlier rule's built-in criterion is the broadest possible
        (``weight >= 0``) and every condition of the earlier rule is also a
        condition of this one. The sync writes every nShift rule with that
        broad built-in criterion, so this is the shape the warning covers.

        Returns ``[{'rule': name, 'by': name}, ...]``.
        """
        shadowed = []
        rules = carrier.price_rule_ids
        for index, rule in enumerate(rules):
            for earlier in rules[:index]:
                if self._rule_shadows(earlier, rule):
                    shadowed.append({
                        'rule': self._rule_label(rule),
                        'by': self._rule_label(earlier),
                    })
                    break
        return shadowed

    def _rule_label(self, rule):
        """A rule's label for the summary: the option name, else the rule."""
        return rule.nshift_option_name or rule.name or str(rule.id)

    @api.model
    def _rule_shadows(self, earlier, rule):
        """True when ``earlier`` matches every delivery ``rule`` matches."""
        if not (earlier.variable == 'weight' and earlier.operator == '>='
                and earlier.max_value <= 0.0):
            return False
        earlier_conditions = {
            (c.parameter, c.operator, c.value) for c in earlier.condition_ids
        }
        rule_conditions = {
            (c.parameter, c.operator, c.value) for c in rule.condition_ids
        }
        if not earlier_conditions:
            return True
        return earlier_conditions <= rule_conditions

    # ------------------------------------------------------------------
    # Summary (task 5.5)
    # ------------------------------------------------------------------
    @api.model
    def _summary_message(self, summary):
        """The human readable sync summary, warnings included."""
        lines = [
            _("nShift price sync for %(carrier)s: %(created)s created, "
              "%(updated)s updated, %(deleted)s deleted, %(skipped)s skipped.")
            % {
                'carrier': summary['carrier_name'],
                'created': summary['created'],
                'updated': summary['updated'],
                'deleted': summary['deleted'],
                'skipped': summary['skipped'],
            }
        ]
        if summary['shadowed']:
            lines.append(_(
                "Warning: %(count)s rule(s) are shadowed by an earlier rule "
                "and can never match (first-match-wins): %(rules)s."
            ) % {
                'count': len(summary['shadowed']),
                'rules': '; '.join(
                    _("%s shadowed by %s") % (item['rule'], item['by'])
                    for item in summary['shadowed']
                ),
            })
        return '\n'.join(lines)
