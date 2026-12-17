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
"""The condition record — one (parameter, operator, value) triple on a price rule.

A ``grid.condition`` says nothing about which carrier it belongs to. The
parameters are the vocabulary of a delivery grid (weight, price, destination
country, number of parcels); the values are compared against the context that
``delivery.carrier._get_condition_context()`` builds for the delivery in
question.

An unknown parameter never matches — see ``grid.category.evaluate_condition()``.
"""

from odoo import fields, models

#: The parameters a condition can test. The names are descriptive keys, not
#: translations: another integration can add its own parameter by extending
#: the selection and ``_get_condition_context()``.
CONDITION_PARAMETERS = [
    ('WEIGHT', 'Weight'),
    ('ALL_PARCEL_WEIGHT', 'All Parcel Weight'),
    ('ANY_PARCEL_WEIGHT', 'Any Parcel Weight'),
    ('PRICE', 'Price'),
    ('PARCEL_QUANTITY', 'Parcel Quantity'),
    ('TO_COUNTRY', 'To Country'),
    ('FROM_COUNTRY', 'From Country'),
]

CONDITION_OPERATORS = [
    ('==', '='),
    ('!=', '!='),
    ('<=', '<='),
    ('<', '<'),
    ('>=', '>='),
    ('>', '>'),
]


class GridCondition(models.Model):
    _name = 'grid.condition'
    _description = 'Delivery Grid Condition'
    _order = 'rule_id, id'

    rule_id = fields.Many2one(
        'delivery.price.rule', string='Price Rule', required=True,
        ondelete='cascade', index=True,
    )
    parameter = fields.Selection(
        CONDITION_PARAMETERS, string='Parameter', required=True,
        help="Delivery property this condition tests.",
    )
    operator = fields.Selection(
        CONDITION_OPERATORS, string='Operator', required=True, default='==',
        help="Comparison applied to the parameter and the value.",
    )
    value = fields.Char(
        string='Value', required=True,
        help="Compared as text for country codes and as a number for the "
             "numeric parameters.",
    )
    # The rule's own name already says what the rule does; a condition's name
    # is only used in warnings and logs.
    name = fields.Char(string='Condition', compute='_compute_name')
    rule_name = fields.Char(related='rule_id.name', string='Price Rule Name')

    def _compute_name(self):
        labels = dict(self._fields['parameter']._description_selection(self.env))
        for condition in self:
            condition.name = '%s %s %s' % (
                labels.get(condition.parameter, condition.parameter),
                condition.operator, condition.value,
            )
