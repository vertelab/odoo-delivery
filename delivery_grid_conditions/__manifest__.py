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
{
    'name': 'Delivery: Grid Conditions',
    'version': '18.0.0.0.0',
    # Version ledger: 14.0 = Odoo version. 1 = Major. Non regressionable code. 2 = Minor. New features that are regressionable. 3 = Bug fixes
    'summary': 'Carrier-independent condition layer on delivery price rules',
    'category': 'Inventory/Delivery',
    'description': """
Delivery: Grid Conditions
=========================

Generic, carrier-independent condition layer on ``delivery.price.rule``.

Odoo 18 has no ``delivery.grid`` / ``delivery.grid.line``: the price model is
``delivery.price.rule`` (One2many ``price_rule_ids`` on ``delivery.carrier``)
where each rule has one built-in criterion (``variable`` / ``operator`` /
``max_value``) and no notion of destination country or number of parcels.
This module adds a list of ``grid.condition`` (parameter, operator, value)
to the rule and makes ``delivery.carrier._get_price_from_picking()`` pick a
rule only when both its built-in criterion and every condition are met.

Nothing in this module knows about any shipping carrier.
    """,
    'author': 'Vertel AB',
    'website': 'https://vertel.se/apps/odoo-delivery/delivery_grid_conditions',
    'license': 'AGPL-3',
    'maintainer': 'Vertel AB',
    'repository': 'https://github.com/vertelab/odoo-delivery',
    'depends': ['delivery'],
    'data': [
        'security/ir.model.access.csv',
        'views/delivery_price_rule_views.xml',
    ],
    'application': False,
    'installable': True,
    'auto_install': False,
}
# vim:expandtab:smartindent:tabstop=4:softtabstop=4:shiftwidth=4:
