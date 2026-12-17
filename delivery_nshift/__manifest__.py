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
    'name': 'Delivery: nShift Go',
    'version': '18.0.0.0.0',
    # Version ledger: 14.0 = Odoo version. 1 = Major. Non regressionable code. 2 = Minor. New features that are regressionable. 3 = Bug fixes
    'summary': 'Delivery integration against nShift Go API',
    'category': 'Inventory/Delivery',
    'description': """
Delivery: nShift Go
===================

Shipping integration against the nShift Go API (OpenAPI 3.1, OAuth2
client-credentials).

Secrets (``clientId`` / ``clientSecret`` and the Event Channel webhook
secret) live in keykeep — the system of record on production. They are
deliberately not stored in ``ir.config_parameter`` or in any field value.
``res.config.settings`` only holds the non-secret account-id,
shipment-channel-id and environment.
    """,
    'author': 'Vertel AB',
    'website': 'https://vertel.se/apps/odoo-delivery/delivery_nshift',
    'license': 'AGPL-3',
    'maintainer': 'Vertel AB',
    'repository': 'https://github.com/vertelab/odoo-delivery',
    'depends': ['delivery', 'stock_delivery', 'delivery_grid_conditions', 'mail'],
    'data': [
        'security/ir.model.access.csv',
        'views/nshift_transport_views.xml',
        'views/stock_picking_views.xml',
        'views/res_config_settings_views.xml',
        'views/delivery_carrier_views.xml',
    ],
    'application': False,
    'installable': True,
    'auto_install': False,
}
# vim:expandtab:smartindent:tabstop=4:softtabstop=4:shiftwidth=4:
