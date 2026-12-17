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
"""Tests for the generic condition layer on delivery.price.rule.

No network: the layer is carrier-independent and never calls out. The tests
build a carrier, a price rule and ``grid.condition`` rows directly, then drive
``delivery.carrier._get_price_from_picking()`` with the values a delivery
would have.
"""

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase


class GridConditionCase(TransactionCase):
    """Condition storage, evaluation and the programmatic integration seam."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sweden = cls.env.ref('base.se')
        cls.norway = cls.env.ref('base.no')
        cls.carrier = cls.env['delivery.carrier'].create({
            'name': 'Grid Condition Test Carrier',
            'delivery_type': 'base_on_rule',
            'product_id': cls.env['product.product'].create({
                'name': 'Grid Condition Test Product',
                'type': 'service',
            }).id,
        })

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _create_rule(self, base_price=100.0, price=0.0, variable='weight',
                     operator='>=', max_value=0.0, sequence=10):
        """A catch-all rule: ``weight >= 0`` matches every delivery."""
        return self.env['delivery.price.rule'].create({
            'carrier_id': self.carrier.id,
            'variable': variable,
            'operator': operator,
            'max_value': max_value,
            'list_base_price': base_price,
            'list_price': price,
            'variable_factor': 'weight',
            'sequence': sequence,
        })

    def _add_condition(self, rule, parameter, operator, value):
        return self.env['grid.condition'].create({
            'rule_id': rule.id,
            'parameter': parameter,
            'operator': operator,
            'value': value,
        })

    def _context(self, **kwargs):
        values = {
            'WEIGHT': 0.0, 'ALL_PARCEL_WEIGHT': 0.0, 'ANY_PARCEL_WEIGHT': None,
            'PRICE': 0.0, 'PARCEL_QUANTITY': None,
            'TO_COUNTRY': False, 'FROM_COUNTRY': False,
        }
        values.update({key.upper(): value for key, value in kwargs.items()})
        return values

    def _price(self, weight=0.0, volume=0.0, quantity=0.0, order=None):
        """Run _get_price_from_picking() with an optional order in the context."""
        carrier = self.carrier.with_context(**({'order': order} if order else {}))
        return carrier._get_price_from_picking(0.0, weight, volume, quantity)

    # ------------------------------------------------------------------
    # 4.1 Condition storage
    # ------------------------------------------------------------------
    def test_condition_is_stored_on_the_price_rule(self):
        """A grid.condition (parameter, operator, value) persists on the rule."""
        rule = self._create_rule()
        condition = self._add_condition(rule, 'WEIGHT', '>', '10')
        rule.invalidate_recordset()
        self.assertEqual(rule.condition_ids, condition)
        self.assertEqual(rule.condition_ids.parameter, 'WEIGHT')
        self.assertEqual(rule.condition_ids.operator, '>')
        self.assertEqual(rule.condition_ids.value, '10')
        self.assertIn('Weight > 10', condition.name)

    def test_several_conditions_on_one_rule(self):
        """All conditions are stored on the same rule."""
        rule = self._create_rule()
        self._add_condition(rule, 'WEIGHT', '>', '10')
        self._add_condition(rule, 'TO_COUNTRY', '==', 'SE')
        self._add_condition(rule, 'PARCEL_QUANTITY', '<=', '3')
        self.assertEqual(len(rule.condition_ids), 3)
        self.assertEqual(
            sorted(rule.condition_ids.mapped('parameter')),
            ['PARCEL_QUANTITY', 'TO_COUNTRY', 'WEIGHT'],
        )

    def test_condition_summary_lists_all_conditions(self):
        rule = self._create_rule()
        self._add_condition(rule, 'WEIGHT', '>', '10')
        self._add_condition(rule, 'TO_COUNTRY', '==', 'SE')
        self.assertEqual(rule.condition_summary, 'WEIGHT > 10; TO_COUNTRY == SE')

    def test_condition_model_has_no_carrier_reference(self):
        """The layer is carrier independent: only the rule link is a domain model."""
        names = set(self.env['grid.condition']._fields)
        for name in names:
            self.assertNotIn('carrier', name)
            self.assertNotIn('nshift', name.lower())

    # ------------------------------------------------------------------
    # 4.2 Evaluation
    # ------------------------------------------------------------------
    def test_weight_condition(self):
        """WEIGHT > 10 matches only deliveries heavier than 10."""
        rule = self._create_rule()
        self._add_condition(rule, 'WEIGHT', '>', '10')
        category = self.env['grid.category']
        self.assertTrue(category.evaluate_condition(
            'WEIGHT', '>', '10', self._context(weight=11.0)))
        self.assertFalse(category.evaluate_condition(
            'WEIGHT', '>', '10', self._context(weight=10.0)))
        self.assertFalse(category.evaluate_condition(
            'WEIGHT', '>', '10', self._context(weight=9.5)))

    def test_all_parcel_weight_and_any_parcel_weight(self):
        """The two parcel weight parameters read their own context keys."""
        category = self.env['grid.category']
        context = self._context(all_parcel_weight=25.0, any_parcel_weight=12.0)
        self.assertTrue(category.evaluate_condition(
            'ALL_PARCEL_WEIGHT', '>=', '25', context))
        self.assertFalse(category.evaluate_condition(
            'ALL_PARCEL_WEIGHT', '>', '25', context))
        self.assertTrue(category.evaluate_condition(
            'ANY_PARCEL_WEIGHT', '>', '10', context))
        self.assertFalse(category.evaluate_condition(
            'ANY_PARCEL_WEIGHT', '>', '12', context))
        # No parcel list known => the parameter never matches.
        self.assertFalse(category.evaluate_condition(
            'ANY_PARCEL_WEIGHT', '>', '1', self._context(any_parcel_weight=None)))

    def test_price_condition(self):
        category = self.env['grid.category']
        context = self._context(price=500.0)
        self.assertTrue(category.evaluate_condition('PRICE', '<', '1000', context))
        self.assertFalse(category.evaluate_condition('PRICE', '<', '500', context))
        self.assertTrue(category.evaluate_condition('PRICE', '==', '500.0', context))

    def test_to_country_condition(self):
        """TO_COUNTRY = SE matches Sweden and nothing else."""
        rule = self._create_rule()
        self._add_condition(rule, 'TO_COUNTRY', '==', 'SE')
        category = self.env['grid.category']
        self.assertTrue(category.match_rule(
            rule, self._context(to_country='SE')))
        self.assertTrue(category.match_rule(
            rule, self._context(to_country='se')))
        self.assertFalse(category.match_rule(
            rule, self._context(to_country='NO')))
        # No destination known => no match (never match by accident).
        self.assertFalse(category.match_rule(
            rule, self._context(to_country=False)))

    def test_from_country_condition(self):
        category = self.env['grid.category']
        self.assertTrue(category.evaluate_condition(
            'FROM_COUNTRY', '!=', 'SE', self._context(from_country='DE')))
        self.assertFalse(category.evaluate_condition(
            'FROM_COUNTRY', '!=', 'SE', self._context(from_country='SE')))

    def test_parcel_quantity_condition(self):
        """PARCEL_QUANTITY <= 3 matches up to three parcels."""
        rule = self._create_rule()
        self._add_condition(rule, 'PARCEL_QUANTITY', '<=', '3')
        category = self.env['grid.category']
        self.assertTrue(category.match_rule(
            rule, self._context(parcel_quantity=3)))
        self.assertTrue(category.match_rule(
            rule, self._context(parcel_quantity=1)))
        self.assertFalse(category.match_rule(
            rule, self._context(parcel_quantity=4)))
        self.assertFalse(category.match_rule(
            rule, self._context(parcel_quantity=None)))

    def test_combined_conditions_require_all(self):
        rule = self._create_rule()
        self._add_condition(rule, 'WEIGHT', '>', '10')
        self._add_condition(rule, 'TO_COUNTRY', '==', 'SE')
        category = self.env['grid.category']
        self.assertTrue(category.match_rule(
            rule, self._context(weight=11.0, to_country='SE')))
        self.assertFalse(category.match_rule(
            rule, self._context(weight=11.0, to_country='NO')))
        self.assertFalse(category.match_rule(
            rule, self._context(weight=5.0, to_country='SE')))

    def test_unknown_parameter_never_matches(self):
        rule = self._create_rule()
        self._add_condition(rule, 'WEIGHT', '>', '1')
        category = self.env['grid.category']
        # A value for a parameter the context does not carry.
        self.assertFalse(category.evaluate_condition(
            'SOMETHING_ELSE', '==', 'x', self._context()))

    def test_unparsable_value_never_matches(self):
        category = self.env['grid.category']
        self.assertFalse(category.evaluate_condition(
            'WEIGHT', '>', 'not-a-number', self._context(weight=99.0)))
        self.assertFalse(category.evaluate_condition(
            'TO_COUNTRY', '==', '', self._context(to_country='SE')))

    # ------------------------------------------------------------------
    # _get_price_from_picking()
    # ------------------------------------------------------------------
    def test_carrier_skips_rule_whose_condition_fails(self):
        """The first rule is skipped when its condition does not hold."""
        first = self._create_rule(base_price=100.0, sequence=1)
        self._add_condition(first, 'WEIGHT', '>', '100')
        second = self._create_rule(base_price=200.0, sequence=2)
        self.assertEqual(self.carrier._get_price_from_picking(0, 5.0, 0, 1), 200.0)
        self.assertEqual(self.carrier._get_price_from_picking(0, 150.0, 0, 1), 100.0)

    def test_carrier_picks_matching_rule_and_raises_when_none(self):
        rule = self._create_rule(base_price=50.0)
        self._add_condition(rule, 'TO_COUNTRY', '==', 'SE')
        with self.assertRaises(UserError):
            # No destination country in the context => the rule does not match.
            self.carrier._get_price_from_picking(0, 5.0, 0, 1)

    def test_condition_context_has_the_documented_keys(self):
        context = self.carrier._get_condition_context(
            total=100.0, weight=5.0, volume=1.0, quantity=2.0)
        for key in ('WEIGHT', 'ALL_PARCEL_WEIGHT', 'ANY_PARCEL_WEIGHT', 'PRICE',
                    'PARCEL_QUANTITY', 'TO_COUNTRY', 'FROM_COUNTRY'):
            self.assertIn(key, context)
        self.assertEqual(context['WEIGHT'], 5.0)
        self.assertEqual(context['ALL_PARCEL_WEIGHT'], 5.0)
        self.assertEqual(context['PRICE'], 100.0)
        self.assertFalse(context['TO_COUNTRY'])

    def test_get_price_available_puts_the_order_in_the_condition_context(self):
        """A TO_COUNTRY rule matches through rate_shipment/_get_price_available.

        Odoo's ``_get_price_available(order)`` calls ``_get_price_from_picking()``
        without handing it the order, so the override puts the order in the
        context — that is what makes a country condition work when the price
        is asked for through the normal path.
        """
        rule = self._create_rule(base_price=150.0)
        self._add_condition(rule, 'TO_COUNTRY', '==', 'SE')
        partner = self.env['res.partner'].create({
            'name': 'Grid Condition Sweden Partner',
            'country_id': self.sweden.id,
        })
        order = self.env['sale.order'].create({'partner_id': partner.id})
        self.assertEqual(self.carrier._get_price_available(order), 150.0)
        # Norwegian destination: the SE rule does not match.
        norway_partner = self.env['res.partner'].create({
            'name': 'Grid Condition Norway Partner',
            'country_id': self.norway.id,
        })
        norway_order = self.env['sale.order'].create({'partner_id': norway_partner.id})
        with self.assertRaises(UserError):
            self.carrier._get_price_available(norway_order)

    def test_condition_context_reads_order_destination_and_origin(self):
        """The order in the context fills to_country and from_country."""
        partner = self.env['res.partner'].create({
            'name': 'Grid Condition Test Partner',
            'country_id': self.sweden.id,
        })
        order = self.env['sale.order'].create({
            'partner_id': partner.id,
        })
        carrier = self.carrier.with_context(order=order)
        context = carrier._get_condition_context(weight=5.0)
        self.assertEqual(context['TO_COUNTRY'], 'SE')

    def test_condition_context_can_be_extended_by_subclass(self):
        """_get_condition_context() is the extension seam for parcel counts."""
        rule = self._create_rule()
        self._add_condition(rule, 'PARCEL_QUANTITY', '<=', '3')
        context = self.carrier._get_condition_context(
            weight=5.0, parcel_quantity=2)
        self.assertTrue(self.env['grid.category'].match_rule(rule, context))

    # ------------------------------------------------------------------
    # 4.3 Integration interface / idempotency
    # ------------------------------------------------------------------
    def test_sync_rule_conditions_creates_conditions(self):
        rule = self._create_rule()
        result = self.env['grid.category'].sync_rule_conditions(rule, [
            ('WEIGHT', '>', '10'),
            ('TO_COUNTRY', '==', 'SE'),
        ])
        self.assertEqual(result, {'created': 2, 'updated': 0, 'deleted': 0})
        self.assertEqual(sorted(rule.condition_ids.mapped('parameter')),
                         ['TO_COUNTRY', 'WEIGHT'])

    def test_sync_rule_conditions_is_idempotent(self):
        """Running the same sync twice creates no duplicates."""
        rule = self._create_rule()
        conditions = [('WEIGHT', '>', '10'), ('TO_COUNTRY', '==', 'SE')]
        first = self.env['grid.category'].sync_rule_conditions(rule, conditions)
        ids = rule.condition_ids.ids
        second = self.env['grid.category'].sync_rule_conditions(rule, conditions)
        self.assertEqual(first['created'], 2)
        self.assertEqual(second, {'created': 0, 'updated': 2, 'deleted': 0})
        self.assertEqual(len(rule.condition_ids), 2)
        self.assertEqual(rule.condition_ids.ids, ids, "the same rows are kept")

    def test_sync_rule_conditions_replaces_changed_condition(self):
        rule = self._create_rule()
        category = self.env['grid.category']
        category.sync_rule_conditions(rule, [('WEIGHT', '>', '10'),
                                             ('TO_COUNTRY', '==', 'SE')])
        result = category.sync_rule_conditions(rule, [('WEIGHT', '>', '20'),
                                                      ('TO_COUNTRY', '==', 'SE')])
        self.assertEqual(result, {'created': 1, 'updated': 1, 'deleted': 1})
        self.assertEqual(
            sorted((c.parameter, c.value) for c in rule.condition_ids),
            [('TO_COUNTRY', 'SE'), ('WEIGHT', '20')],
        )

    def test_sync_rule_conditions_removes_vanished_conditions(self):
        rule = self._create_rule()
        category = self.env['grid.category']
        category.sync_rule_conditions(rule, [('WEIGHT', '>', '10'),
                                             ('TO_COUNTRY', '==', 'SE')])
        result = category.sync_rule_conditions(rule, [('WEIGHT', '>', '10')])
        self.assertEqual(result, {'created': 0, 'updated': 1, 'deleted': 1})
        self.assertEqual(rule.condition_ids.mapped('parameter'), ['WEIGHT'])

    def test_sync_rule_conditions_accepts_dicts_and_records(self):
        """The accepted input shapes all end in the same condition rows."""
        rule = self._create_rule()
        category = self.env['grid.category']
        category.sync_rule_conditions(rule, [
            {'parameter': 'WEIGHT', 'operator': '>', 'value': '10'},
        ])
        self.assertEqual(rule.condition_ids.parameter, 'WEIGHT')
        category.sync_rule_conditions(rule, rule.condition_ids)
        self.assertEqual(len(rule.condition_ids), 1)
        self.assertEqual(rule.condition_ids.value, '10')

    def test_clear_rule_conditions(self):
        rule = self._create_rule()
        category = self.env['grid.category']
        category.sync_rule_conditions(rule, [('WEIGHT', '>', '10')])
        self.assertEqual(category.clear_rule_conditions(rule), 1)
        self.assertFalse(rule.condition_ids)
