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
"""``delivery.price.rule`` grows a list of conditions.

The built-in criterion (``variable``/``operator``/``max_value``) stays the
rule's own first-class field; ``condition_ids`` adds the criteria Odoo's
model has no field for at all (destination country, number of parcels, a
price ceiling) and is evaluated on top of it by
``delivery.carrier._get_price_from_picking()``.
"""

from odoo import fields, models


class DeliveryPriceRule(models.Model):
    _inherit = 'delivery.price.rule'

    condition_ids = fields.One2many(
        'grid.condition', 'rule_id', string='Conditions',
        help="All conditions must hold, in addition to the rule's own "
             "criterion, for the rule to match a delivery.",
    )
    condition_summary = fields.Char(
        string='Conditions Summary', compute='_compute_condition_summary',
        help="Human readable list of the conditions, used in views and in "
             "sync warnings.",
    )

    def _compute_condition_summary(self):
        for rule in self:
            rule.condition_summary = '; '.join(
                '%s %s %s' % (condition.parameter, condition.operator,
                              condition.value or '')
                for condition in rule.condition_ids
            )
