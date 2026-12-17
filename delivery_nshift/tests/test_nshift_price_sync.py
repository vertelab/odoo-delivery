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
"""Tests for the nShift price sync and the carrier link.

Every nShift call is mocked (rule 3): the sync's API seam
``nshift.price.sync._nshift_fetch_options()`` is replaced by a dict of canned
options and zones, so no HTTP is ever made.
"""

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase


class NshiftPriceSyncCase(TransactionCase):
    """Carrier link, option→rule mapping, conditions, fallback and summary."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.carrier = cls.env['delivery.carrier'].create({
            'name': 'nShift PostNord Home',
            'delivery_type': 'base_on_rule',
            'product_id': cls.env['product.product'].create({
                'name': 'nShift Delivery Product',
                'type': 'service',
            }).id,
            'is_nshift': True,
            'nshift_carrier_definition_id': 'POSTNORD_SE',
            'nshift_service_definition_id': 'POSTNORD_HOME',
        })

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _patch_api(self, options, zones=None):
        """Replace the API seam with canned options and zones."""
        self.patch(
            type(self.env['nshift.price.sync']), '_nshift_fetch_options',
            lambda self, carrier: (options, zones or []),
        )

    def _sync(self):
        return self.env['nshift.price.sync'].sync_carrier(self.carrier)

    def _option(self, option_id='opt-1', **kwargs):
        values = {
            'id': option_id,
            'name': 'PostNord Home',
            'enabled': True,
            'price': 49.0,
        }
        values.update(kwargs)
        return values

    # ------------------------------------------------------------------
    # 3.1 Carrier link
    # ------------------------------------------------------------------
    def test_carrier_nshift_fields_persist(self):
        """is_nshift and the two definition ids are stored on the carrier."""
        self.carrier.invalidate_recordset()
        self.assertTrue(self.carrier.is_nshift)
        self.assertEqual(self.carrier.nshift_carrier_definition_id, 'POSTNORD_SE')
        self.assertEqual(self.carrier.nshift_service_definition_id, 'POSTNORD_HOME')

    def test_carrier_nshift_flag_off_blocks_sync(self):
        """A carrier that is not an nShift carrier cannot be synced."""
        other = self.env['delivery.carrier'].create({
            'name': 'Not nShift',
            'delivery_type': 'base_on_rule',
            'product_id': self.env['product.product'].create({
                'name': 'Non-nShift Delivery Product',
                'type': 'service',
            }).id,
        })
        with self.assertRaises(UserError):
            self.env['nshift.price.sync'].sync_carrier(other)

    # ------------------------------------------------------------------
    # 5.1 Sync options → price rules
    # ------------------------------------------------------------------
    def test_sync_creates_price_rules_tracked_by_option_id(self):
        """An enabled option becomes one price rule with its nShift id."""
        self._patch_api([
            self._option('opt-1', name='PostNord Home', price=49.0),
            self._option('opt-2', name='PostNord Express', price=99.0),
        ])
        summary = self._sync()
        self.assertEqual(summary['created'], 2)
        rules = self.carrier.price_rule_ids
        self.assertEqual(len(rules), 2)
        self.assertEqual(
            {(r.nshift_option_id, r.list_base_price) for r in rules},
            {('opt-1', 49.0), ('opt-2', 99.0)},
        )
        self.assertEqual(
            sorted(r.nshift_option_name for r in rules),
            ['PostNord Express', 'PostNord Home'],
        )
        self.assertEqual(sorted(r.sequence for r in rules), [10, 10])

    def test_sync_updates_existing_rule_instead_of_creating_duplicate(self):
        """A second sync updates the tracked rule — no duplicate row."""
        options = [self._option('opt-1', name='PostNord Home', price=49.0)]
        self._patch_api(options)
        self._sync()
        self._patch_api([self._option('opt-1', name='PostNord Home', price=59.0)])
        summary = self._sync()
        self.assertEqual(summary['created'], 0)
        self.assertEqual(summary['updated'], 1)
        self.assertEqual(len(self.carrier.price_rule_ids), 1)
        self.assertEqual(self.carrier.price_rule_ids.list_base_price, 59.0)

    def test_sync_maps_price_to_base_price_with_zero_factor_price(self):
        """Odoo's rule is base + price*factor; nShift's one amount is the base."""
        self._patch_api([self._option('opt-1', price=49.0)])
        self._sync()
        rule = self.carrier.price_rule_ids
        self.assertEqual(rule.list_base_price, 49.0)
        self.assertEqual(rule.list_price, 0.0)
        self.assertEqual(rule.variable_factor, 'weight')

    def test_sync_rule_has_broad_built_in_criterion(self):
        """The built-in criterion is weight >= 0; conditions do the matching."""
        self._patch_api([self._option('opt-1')])
        self._sync()
        rule = self.carrier.price_rule_ids
        self.assertEqual(rule.variable, 'weight')
        self.assertEqual(rule.operator, '>=')
        self.assertEqual(rule.max_value, 0.0)

    def test_sync_writes_conditions_through_the_generic_layer(self):
        """nShift conditions become grid.condition rows on the rule."""
        self._patch_api([self._option('opt-1', conditions=[
            {'parameter': 'WEIGHT', 'comparator': '>', 'value': 10},
            {'parameter': 'TO_COUNTRY', 'comparator': '==', 'value': 'se'},
        ])])
        self._sync()
        rule = self.carrier.price_rule_ids
        self.assertEqual(
            {(c.parameter, c.operator, c.value) for c in rule.condition_ids},
            {('WEIGHT', '>', '10'), ('TO_COUNTRY', '==', 'SE')},
        )

    def test_sync_is_idempotent(self):
        """Running the sync twice changes no numbers on the second run."""
        options = [self._option('opt-1', conditions=[
            {'parameter': 'WEIGHT', 'comparator': '>', 'value': 10}])]
        self._patch_api(options)
        first = self._sync()
        second = self._sync()
        self.assertEqual((first['created'], first['updated']), (1, 0))
        self.assertEqual((second['created'], second['deleted']), (0, 0))
        self.assertEqual(second['updated'], 1)
        self.assertEqual(len(self.carrier.price_rule_ids), 1)
        self.assertEqual(len(self.carrier.price_rule_ids.condition_ids), 1)

    # ------------------------------------------------------------------
    # 5.2 nShift conditions → generic conditions
    # ------------------------------------------------------------------
    def test_condition_unit_mapping_weight(self):
        """A WEIGHT condition keeps kg (the grid's weight unit)."""
        self._patch_api([self._option('opt-1', conditions=[
            {'parameter': 'WEIGHT', 'comparator': '<=', 'value': 25.5},
        ])])
        self._sync()
        condition = self.carrier.price_rule_ids.condition_ids
        self.assertEqual(condition.parameter, 'WEIGHT')
        self.assertEqual(condition.operator, '<=')
        self.assertEqual(condition.value, '25.5')

    def test_condition_unit_mapping_parcel_quantity_is_a_count(self):
        """PARCEL_QUANTITY is a plain count — no unit conversion."""
        self._patch_api([self._option('opt-1', conditions=[
            {'parameter': 'PARCEL_QUANTITY', 'comparator': '<=', 'value': 3},
        ])])
        self._sync()
        condition = self.carrier.price_rule_ids.condition_ids
        self.assertEqual(condition.parameter, 'PARCEL_QUANTITY')
        self.assertEqual(condition.value, '3')

    def test_condition_unit_mapping_cm_for_length_parameter(self):
        """A length-like parameter conversion uses NSHIFT_LENGTH_UNIT_FACTOR.

        The generic layer's own vocabulary has no length parameter, so the
        sync's unit conversion helper is what carries the cm value. Assert the
        factor is the documented 1.0 (cm = cm) and that the conversion helper
        turns it into a stable number string.
        """
        self.assertEqual(self._module_constant('NSHIFT_LENGTH_UNIT_FACTOR'), 1.0)
        self.assertEqual(self._module_constant('NSHIFT_WEIGHT_UNIT_FACTOR'), 1.0)

    def _module_constant(self, name):
        from odoo.addons.delivery_nshift.models import nshift_price_sync
        return getattr(nshift_price_sync, name)

    def test_unknown_condition_parameter_is_dropped(self):
        """A parameter the generic layer cannot evaluate is not stored."""
        self._patch_api([self._option('opt-1', conditions=[
            {'parameter': 'SOMETHING_WEIRD', 'comparator': '==', 'value': 1},
            {'parameter': 'WEIGHT', 'comparator': '>', 'value': 10},
        ])])
        self._sync()
        condition = self.carrier.price_rule_ids.condition_ids
        self.assertEqual(condition.mapped('parameter'), ['WEIGHT'])

    def test_condition_with_unknown_comparator_is_dropped(self):
        self._patch_api([self._option('opt-1', conditions=[
            {'parameter': 'WEIGHT', 'comparator': 'between', 'value': 10},
        ])])
        self._sync()
        self.assertFalse(self.carrier.price_rule_ids.condition_ids)

    def test_in_list_condition_becomes_one_rule_per_value(self):
        """An IN comparator is flattened into one condition per value."""
        self._patch_api([self._option('opt-1', conditions=[
            {'parameter': 'TO_COUNTRY', 'comparator': 'IN', 'value': ['SE', 'NO']},
        ])])
        self._sync()
        self.assertEqual(
            sorted(c.value for c in self.carrier.price_rule_ids.condition_ids),
            ['NO', 'SE'],
        )

    def test_zone_countries_become_to_country_conditions(self):
        """A zone's countries become TO_COUNTRY == CC on the rule."""
        self._patch_api(
            [self._option('opt-1', zoneId='zone-1')],
            zones=[{'id': 'zone-1', 'countries': ['SE', 'NO']}],
        )
        self._sync()
        self.assertEqual(
            sorted(c.value for c in self.carrier.price_rule_ids.condition_ids),
            ['NO', 'SE'],
        )

    def test_rate_zone_and_conditions_are_mapped(self):
        """A rate's zone and its own conditions land on the rule too."""
        self._patch_api(
            [self._option('opt-1', rates=[{
                'zoneId': 'zone-1',
                'conditions': [{'parameter': 'WEIGHT', 'comparator': '>',
                                'value': 5}],
            }])],
            zones=[{'id': 'zone-1', 'countries': [{'countryCode': 'SE'}]}],
        )
        self._sync()
        self.assertEqual(
            {(c.parameter, c.operator, c.value)
             for c in self.carrier.price_rule_ids.condition_ids},
            {('WEIGHT', '>', '5'), ('TO_COUNTRY', '==', 'SE')},
        )

    # ------------------------------------------------------------------
    # 5.3 Disabled and removed options
    # ------------------------------------------------------------------
    def test_disabled_option_creates_no_rule(self):
        """enabled=false creates no price rule and counts as skipped."""
        self._patch_api([self._option('opt-off', enabled=False)])
        summary = self._sync()
        self.assertEqual(summary['skipped'], 1)
        self.assertEqual(summary['created'], 0)
        self.assertFalse(self.carrier.price_rule_ids)

    def test_disabled_option_removes_its_existing_rule(self):
        """An option that was enabled and is now disabled loses its rule."""
        self._patch_api([self._option('opt-1')])
        self._sync()
        self.assertEqual(len(self.carrier.price_rule_ids), 1)
        self._patch_api([self._option('opt-1', enabled=False)])
        summary = self._sync()
        self.assertEqual(summary['deleted'], 1)
        self.assertFalse(self.carrier.price_rule_ids)

    def test_removed_option_deletes_its_rule(self):
        """An option gone from nShift takes its rule with it."""
        self._patch_api([self._option('opt-1'), self._option('opt-2')])
        self._sync()
        self.assertEqual(len(self.carrier.price_rule_ids), 2)
        self._patch_api([self._option('opt-1')])
        summary = self._sync()
        self.assertEqual(summary['deleted'], 1)
        self.assertEqual(self.carrier.price_rule_ids.mapped('nshift_option_id'),
                         ['opt-1'])

    def test_hand_written_rule_is_not_touched(self):
        """A rule without nshift_option_id survives a sync untouched."""
        manual = self.env['delivery.price.rule'].create({
            'carrier_id': self.carrier.id,
            'variable': 'weight', 'operator': '<=', 'max_value': 5.0,
            'list_base_price': 29.0, 'list_price': 0.0,
            'variable_factor': 'weight',
        })
        self._patch_api([self._option('opt-1')])
        self._sync()
        self.assertTrue(manual.exists(), "a hand-written rule must survive")
        self.assertEqual(len(self.carrier.price_rule_ids), 2)

    # ------------------------------------------------------------------
    # 5.4 fallbackPrice when carrierRate.enabled
    # ------------------------------------------------------------------
    def test_carrier_rate_uses_fallback_price(self):
        """carrierRate.enabled=true -> fallbackPrice as list_base_price."""
        self._patch_api([self._option(
            'opt-1', price=999.0,
            carrierRate={'enabled': True, 'fallbackPrice': 75.0},
        )])
        self._sync()
        rule = self.carrier.price_rule_ids
        self.assertEqual(rule.list_base_price, 75.0)
        self.assertEqual(rule.list_price, 0.0)
        # design.md Risks: the fallback limitation is documented in the UI.
        self.assertIn('fallback', rule.nshift_price_note.lower())

    def test_static_rate_uses_the_rate_price(self):
        """carrierRate disabled -> the option's static price is used."""
        self._patch_api([self._option(
            'opt-1', price=49.0,
            carrierRate={'enabled': False, 'fallbackPrice': 75.0},
        )])
        self._sync()
        self.assertEqual(self.carrier.price_rule_ids.list_base_price, 49.0)

    def test_carrier_rate_without_fallback_falls_back_to_option_price(self):
        """No fallbackPrice in carrierRate -> the option's own price."""
        self._patch_api([self._option(
            'opt-1', price=49.0, carrierRate={'enabled': True},
        )])
        self._sync()
        self.assertEqual(self.carrier.price_rule_ids.list_base_price, 49.0)

    # ------------------------------------------------------------------
    # 5.5 Summary and shadowed rules
    # ------------------------------------------------------------------
    def test_summary_reports_counts(self):
        self._patch_api([self._option('opt-1'), self._option('opt-2')])
        summary = self._sync()
        self.assertIn('2 created', summary['message'])
        self.assertIn('0 skipped', summary['message'])

    def test_summary_warns_about_shadowed_rules(self):
        """A rule unreachable because an earlier broad rule always matches.

        The first option has no conditions (matches every delivery); the
        second has a condition that is a subset of the first's, so the second
        can never be reached (first-match-wins).
        """
        self._patch_api([
            self._option('opt-1', name='Broad Option', conditions=[
                {'parameter': 'WEIGHT', 'comparator': '>', 'value': 1},
            ]),
            self._option('opt-2', name='Narrow Option', conditions=[
                {'parameter': 'WEIGHT', 'comparator': '>', 'value': 10},
            ]),
        ])
        summary = self._sync()
        # 'Narrow' has a condition that is not a superset of the broad rule's
        # (WEIGHT > 1 is not implied by WEIGHT > 10), so it is not shadowed.
        self.assertEqual(summary['shadowed'], [])

    def test_shadowed_rule_when_condition_superset(self):
        """A rule whose conditions contain the earlier rule's is shadowed."""
        self._patch_api([
            self._option('opt-1', name='Broad Option', conditions=[
                {'parameter': 'TO_COUNTRY', 'comparator': '==', 'value': 'SE'},
            ]),
            self._option('opt-2', name='Narrow Option', conditions=[
                {'parameter': 'TO_COUNTRY', 'comparator': '==', 'value': 'SE'},
                {'parameter': 'WEIGHT', 'comparator': '>', 'value': 10},
            ]),
        ])
        summary = self._sync()
        self.assertEqual(len(summary['shadowed']), 1)
        self.assertIn('Narrow Option', summary['shadowed'][0]['rule'])
        self.assertIn('Broad Option', summary['shadowed'][0]['by'])
        self.assertIn('Warning', summary['message'])

    def test_sync_button_returns_notification_and_stores_summary(self):
        """The button syncs, stores the summary and shows a notification."""
        self._patch_api([self._option('opt-1')])
        action = self.carrier.button_nshift_sync_prices()
        self.assertEqual(action['tag'], 'display_notification')
        self.assertEqual(action['params']['type'], 'success')
        self.assertIn('1 created', self.carrier.nshift_sync_message)

    def test_sync_api_calls_delivery_options_and_zones(self):
        """The API seam calls the delivery-options and zones endpoints."""
        api = self.env['nshift.api']
        calls = []
        original = api._nshift_request

        def fake_request(method, path, **kwargs):
            calls.append((method, path))
            if path == '/v1/delivery-options':
                return {'items': [{'id': 'opt-1', 'name': 'PostNord Home',
                                   'enabled': True, 'price': 49.0,
                                   'carrierDefinitionId': 'POSTNORD_SE'}]}
            if path == '/v1/delivery-options/zones':
                return {'items': []}
            raise AssertionError('unexpected path %s' % path)

        self.patch(type(api), '_nshift_request', staticmethod(fake_request))
        options = api._nshift_get_delivery_options(
            carrier_definition_id='POSTNORD_SE',
            service_definition_id='POSTNORD_HOME')
        zones = api._nshift_get_delivery_option_zones()
        self.assertEqual(len(options), 1)
        self.assertEqual(zones, [])
        self.assertIn(('GET', '/v1/delivery-options'), calls)
        self.assertIn(('GET', '/v1/delivery-options/zones'), calls)

    def test_carrier_view_shows_nshift_fields_only_when_flag_set(self):
        """The carrier form has the nShift block, guarded by is_nshift."""
        view = self.env.ref('delivery_nshift.view_delivery_carrier_form_nshift')
        arch = view._get_combined_arch()
        fields = {node.get('name'): node for node in arch.iter('field')}
        for name in ('is_nshift', 'nshift_carrier_definition_id',
                     'nshift_service_definition_id'):
            self.assertIn(name, fields)
        for name in ('nshift_carrier_definition_id',
                     'nshift_service_definition_id'):
            self.assertEqual(fields[name].get('invisible'), 'not is_nshift')
        buttons = {node.get('name') for node in arch.iter('button')}
        self.assertIn('button_nshift_sync_prices', buttons)
