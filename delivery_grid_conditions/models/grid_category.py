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
"""The evaluation and the integration interface of the condition layer.

``grid.category`` is the single place that knows how a condition is compared
against a delivery. Keeping it a model (rather than private helpers on
``delivery.price.rule``) lets a shipping integration inject knowledge the
Odoo base models do not carry — the number of parcels, a parcel list, the
origin country — without touching the rule model (it overrides
``delivery.carrier._get_condition_context()``).

Two things live here:

* **Evaluation** (``evaluate_condition()``, ``evaluate_conditions()``,
  ``match_rule()``) — used by ``delivery.carrier._get_price_from_picking()``.
* **The integration interface** (``sync_rule_conditions()``) — a shipping
  integration hands over the conditions of one delivery option and the layer
  makes the rule's ``grid.condition`` records equal to that list, without
  duplicates. This is what makes an integration idempotent: run the sync twice
  and the conditions are written once.
"""

import logging

from odoo import api, models
from odoo.tools import float_is_zero

_logger = logging.getLogger(__name__)

#: Parameters compared as numbers. A condition value that is not a number can
#: never match (and is worth a warning — it is a data error).
NUMERIC_PARAMETERS = frozenset([
    'WEIGHT', 'ALL_PARCEL_WEIGHT', 'ANY_PARCEL_WEIGHT', 'PRICE', 'PARCEL_QUANTITY',
])

#: Parameters compared as codes: the context value is a country code.
CODE_PARAMETERS = frozenset(['TO_COUNTRY', 'FROM_COUNTRY'])

#: Two float values count as equal within this many decimals.
FLOAT_DECIMALS = 6

#: Context keys a condition may look at, with their 'no data' value. The keys
#: are the parameter names themselves — one spelling per concept. A key that is
#: absent (or ``None``) never matches, so an integration that cannot know the
#: origin country simply does not fill ``FROM_COUNTRY`` and a condition on it
#: makes the rule a non-match instead of a wrong match.
DEFAULT_CONDITION_CONTEXT = {
    'WEIGHT': 0.0,
    'ALL_PARCEL_WEIGHT': 0.0,
    'ANY_PARCEL_WEIGHT': None,
    'PRICE': 0.0,
    'PARCEL_QUANTITY': None,
    'TO_COUNTRY': False,
    'FROM_COUNTRY': False,
}


class GridCategory(models.Model):
    _name = 'grid.category'
    _description = 'Delivery Grid Condition Evaluation'

    # ------------------------------------------------------------------
    # Context
    # ------------------------------------------------------------------
    @api.model
    def _empty_condition_context(self):
        """A copy of the empty delivery context: every parameter, no data."""
        return dict(DEFAULT_CONDITION_CONTEXT)

    @api.model
    def _parse_condition_value(self, parameter, value):
        """Return the comparable value of a condition, or ``None`` if unusable.

        Numeric parameters are parsed to float; code parameters are kept as an
        upper-cased string. A value that cannot be read for its parameter is a
        non-match (and a warning) rather than an exception: one broken row must
        not take the whole carrier's pricing down.
        """
        if isinstance(value, str):
            value = value.strip()
        if value is None or value == '':
            _logger.warning(
                "Condition on %s has no value — it never matches.", parameter)
            return None
        if parameter in NUMERIC_PARAMETERS:
            try:
                return float(value)
            except (TypeError, ValueError):
                _logger.warning(
                    "Condition %s=%r is not a number — it never matches.",
                    parameter, value)
                return None
        if parameter in CODE_PARAMETERS:
            return str(value).upper()
        return value

    @api.model
    def evaluate_condition(self, parameter, operator, value, context):
        """True when ``parameter operator value`` holds in ``context``."""
        if parameter not in context:
            _logger.warning(
                "Condition parameter %s is not in the delivery context — "
                "it never matches.", parameter)
            return False
        if operator not in dict(
                self.env['grid.condition']._fields['operator'].selection):
            _logger.warning(
                "Condition operator %r is not supported — it never matches.",
                operator)
            return False
        actual = context.get(parameter)
        expected = self._parse_condition_value(parameter, value)
        if expected is None:
            return False
        if parameter in NUMERIC_PARAMETERS:
            if actual is None or actual is False:
                return False
            try:
                actual = float(actual)
            except (TypeError, ValueError):
                return False
            return self._compare_numbers(actual, operator, expected)
        if not actual:
            return False
        return self._compare_codes(str(actual).strip().upper(), operator, expected)

    @api.model
    def _compare_numbers(self, actual, operator, expected):
        if operator == '==':
            return float_is_zero(actual - expected, precision_digits=FLOAT_DECIMALS)
        if operator == '!=':
            return not float_is_zero(actual - expected, precision_digits=FLOAT_DECIMALS)
        if operator == '<=':
            return actual <= expected
        if operator == '<':
            return actual < expected
        if operator == '>=':
            return actual >= expected
        if operator == '>':
            return actual > expected
        return False

    @api.model
    def _compare_codes(self, actual, operator, expected):
        if operator == '==':
            return actual == expected
        if operator == '!=':
            return actual != expected
        if operator == '<=':
            return actual <= expected
        if operator == '<':
            return actual < expected
        if operator == '>=':
            return actual >= expected
        if operator == '>':
            return actual > expected
        return False

    @api.model
    def evaluate_conditions(self, conditions, context):
        """True when every condition in ``conditions`` holds.

        ``conditions`` is a recordset of ``grid.condition`` or a list of
        ``(parameter, operator, value)`` triples (the shape an integration
        hands over in the sync).
        """
        for condition in conditions:
            if isinstance(condition, (tuple, list)):
                parameter, operator, value = condition
            else:
                parameter, operator, value = (
                    condition.parameter, condition.operator, condition.value)
            if not self.evaluate_condition(parameter, operator, value, context):
                return False
        return True

    @api.model
    def match_rule(self, rule, context):
        """True when ``rule``'s conditions all hold in ``context``.

        The rule's *built-in* criterion (``variable``/``operator``/
        ``max_value``) is deliberately not tested here: that is the caller's
        half of the match, and testing it twice would be a second spelling of
        the same criterion.
        """
        return self.evaluate_conditions(rule.condition_ids, context)

    # ------------------------------------------------------------------
    # Integration interface
    # ------------------------------------------------------------------
    @api.model
    def _normalize_condition_rows(self, conditions):
        """Turn the accepted input shapes into canonical ``(p, o, v)`` triples.

        Accepts ``grid.condition`` records, ``(parameter, operator, value)``
        triples and ``{'parameter': ..., 'operator': ..., 'value': ...}``
        dicts. The value is kept as the string the API sends so that a second
        sync of the same payload produces an identical row.
        """
        rows = []
        for condition in conditions or []:
            if isinstance(condition, dict):
                parameter = condition.get('parameter')
                operator = condition.get('operator')
                value = condition.get('value')
            elif isinstance(condition, (tuple, list)):
                parameter, operator, value = condition
            else:
                parameter = condition.parameter
                operator = condition.operator
                value = condition.value
            rows.append((parameter or '', operator or '==',
                         '' if value is None else str(value).strip()))
        return rows

    @api.model
    def sync_rule_conditions(self, rule, conditions):
        """Make ``rule.condition_ids`` equal to ``conditions`` — idempotently.

        Returns ``{'created': int, 'updated': int, 'deleted': int}``: the rows
        this call created, kept in place and removed. Re-running the same call
        keeps the same records (``created`` and ``deleted`` are 0), which is
        what makes a shipping integration's price sync safe to repeat.
        """
        rule.ensure_one()
        wanted = self._normalize_condition_rows(conditions)
        existing = rule.condition_ids
        kept = self.env['grid.condition']
        created = updated = 0
        for parameter, operator, value in wanted:
            condition = (existing - kept).filtered(lambda c: (
                c.parameter == parameter and c.operator == operator
                and (c.value or '') == value))
            if condition:
                kept |= condition[0]
                updated += 1
                continue
            condition = self.env['grid.condition'].create({
                'rule_id': rule.id,
                'parameter': parameter,
                'operator': operator,
                'value': value,
            })
            kept |= condition
            created += 1
        stale = rule.condition_ids - kept
        deleted = len(stale)
        if stale:
            stale.unlink()
        return {'created': created, 'updated': updated, 'deleted': deleted}

    @api.model
    def clear_rule_conditions(self, rule):
        """Remove every condition from ``rule`` (the rule then matches on its
        built-in criterion alone). Returns the number removed."""
        rule.ensure_one()
        count = len(rule.condition_ids)
        if count:
            rule.condition_ids.unlink()
        return count
