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
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#    GNU Affero General Public License for more details.
#
#    You should have received a copy of the GNU Affero General Public License
#    along with this program. If not, see <http://www.gnu.org/licenses/>.
#
##############################################################################
"""nShift client credentials as a fallback on ``res.company``.

keykeep is the system of record for the clientId/clientSecret pair, and
``nshift.api._get_nshift_secret()`` reads it first. But keykeep is not
installed everywhere (a stage or a development database may not have it),
and without it every nShift call fails with "clientId/clientSecret are
missing".

These two fields are the fallback: they are only used when keykeep has no
credential. They live on ``res.company`` (not ``res.config.settings``) so
the value survives the settings form being saved repeatedly, and the
secret is a ``Char`` with ``groups="base.group_system"`` so only system
administrators can see or set it.
"""

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    nshift_client_id = fields.Char(
        string='nShift Client ID (fallback)',
        groups='base.group_system',
        help="Fallback for the nShift Go clientId when keykeep has no "
             "credential (purpose nshift_client_id). Used only when keykeep "
             "does not supply the pair.",
    )
    nshift_client_secret = fields.Char(
        string='nShift Client Secret (fallback)',
        groups='base.group_system',
        help="Fallback for the nShift Go clientSecret when keykeep has no "
             "credential (purpose nshift_client_secret). Used only when "
             "keykeep does not supply the pair.",
    )
