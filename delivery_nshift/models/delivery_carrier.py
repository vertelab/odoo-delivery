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
"""A ``delivery.carrier`` that books against nShift Go.

Three fields tie an Odoo delivery method to nShift:

``is_nshift``
    this method is an nShift Go delivery method (its price rules are synced
    from nShift Delivery Options);
``nshift_carrier_definition_id``
    the ``carrierDefinitionId`` sent in the booking (e.g. ``POSTNORD_SE``);
``nshift_service_definition_id``
    the ``serviceDefinitionId`` sent in the booking.

The ids are nShift's identifiers, not Odoo's: they are strings and are sent
as-is. ``nshift_environment`` (on ``res.config.settings``) picks which
environment's definitions they refer to — STAGING/PRODUCTION/DEMO is the
``mode`` of the definition, not a different API host.
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class DeliveryCarrier(models.Model):
    _inherit = 'delivery.carrier'

    is_nshift = fields.Boolean(
        string='nShift Go', default=False,
        help="Price rules are synced from nShift Go Delivery Options and "
             "shipments are booked against nShift Go.",
    )
    nshift_carrier_definition_id = fields.Char(
        string='nShift Carrier Definition ID',
        help="carrierDefinitionId from nShift Go (e.g. POSTNORD_SE).",
    )
    nshift_service_definition_id = fields.Char(
        string='nShift Service Definition ID',
        help="serviceDefinitionId from nShift Go.",
    )
    nshift_sync_message = fields.Text(
        string='Last nShift Sync', readonly=True, copy=False,
        help="Summary of the last price sync, including warnings.",
    )

    @api.constrains('is_nshift', 'nshift_carrier_definition_id',
                    'nshift_service_definition_id')
    def _check_nshift_definitions(self):
        """An nShift carrier must name the definitions it books with."""
        for carrier in self.filtered('is_nshift'):
            missing = [
                label for field, label in (
                    ('nshift_carrier_definition_id', 'Carrier Definition ID'),
                    ('nshift_service_definition_id', 'Service Definition ID'),
                ) if not (carrier[field] or '').strip()
            ]
            if missing:
                raise ValidationError(
                    "nShift Go delivery method %s is missing: %s."
                    % (carrier.name, ', '.join(missing)))

    def button_nshift_sync_prices(self):
        """Sync the price rules from nShift Delivery Options (task 5.5).

        The summary is stored on the carrier and shown as a notification, so
        the counts and the shadowed-rule warning survive a page reload.
        """
        self.ensure_one()
        summary = self.env['nshift.price.sync'].sync_carrier(self)
        self.nshift_sync_message = summary['message']
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('nShift price sync'),
                'message': summary['message'],
                'type': 'success' if summary['ok'] else 'danger',
                'sticky': bool(summary['shadowed']) or not summary['ok'],
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
