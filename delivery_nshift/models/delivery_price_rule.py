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
"""The nShift tracking key on a price rule.

``nshift_option_id`` is the id of the nShift Go Delivery Option the rule was
synced from. It is what makes the price sync idempotent: the second sync finds
the rule by this key and updates it instead of creating a duplicate, and a
rule whose option vanished from nShift is found by the same key and removed.

A rule without ``nshift_option_id`` is hand-written in Odoo and is never
touched by the sync.
"""

from odoo import fields, models


class DeliveryPriceRule(models.Model):
    _inherit = 'delivery.price.rule'

    nshift_option_id = fields.Char(
        string='nShift Delivery Option ID', index=True, copy=False,
        help="Id of the nShift Go Delivery Option this rule was synced from. "
             "Empty for a rule written by hand.",
    )
    nshift_option_name = fields.Char(
        string='nShift Delivery Option', copy=False,
        help="The name of the nShift Delivery Option. Odoo computes the "
             "price rule's own name from its criterion, so the option name "
             "lives here and is what the sync summary reports.",
    )
    nshift_price_note = fields.Char(
        string='nShift Price Note', readonly=True, copy=False,
        help="Why the rule has this price — e.g. that it is nShift's "
             "fallback price for a carrier-rate delivery option.",
    )
