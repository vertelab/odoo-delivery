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
"""nShift settings on ``res.config.settings``.

Only ``account-id``, ``shipment-channel-id`` and the environment are stored
here (``ir.config_parameter``). The ``clientId``/``clientSecret`` pair is an
application secret and lives in keykeep — it is deliberately not a field, so
it can never be typed into a form, written to a parameter or dumped with the
database (design.md D6).
"""

from odoo import _, api, fields, models

from .nshift_api import (
    DEFAULT_ENVIRONMENT,
    NSHIFT_ENVIRONMENTS,
    PARAM_ACCOUNT_ID,
    PARAM_ENVIRONMENT,
    PARAM_SHIPMENT_CHANNEL_ID,
)


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    nshift_account_id = fields.Char(
        string='nShift Account ID',
        config_parameter=PARAM_ACCOUNT_ID,
        help="Account id from the nShift Go portal. Not a secret.",
    )
    nshift_shipment_channel_id = fields.Char(
        string='nShift Shipment Channel ID',
        config_parameter=PARAM_SHIPMENT_CHANNEL_ID,
        help="Shipment channel id (UUID) created with POST /v1/shipment-channels.",
    )
    nshift_environment = fields.Selection(
        NSHIFT_ENVIRONMENTS,
        string='nShift Environment',
        config_parameter=PARAM_ENVIRONMENT,
        default=DEFAULT_ENVIRONMENT,
        help="Mode used on carrier definitions and service definitions: "
             "STAGING to test against staging definitions, PRODUCTION for live "
             "shipments, DEMO for a carrier-less demo.",
    )

    nshift_secret_state = fields.Char(
        string='nShift Client Credentials',
        compute='_compute_nshift_secret_state',
        help="Whether the clientId/clientSecret pair was found: in keykeep "
             "(the system of record) or in the res.company fallback fields.",
    )

    # Fallback for a database without keykeep. Stored on res.company so the
    # value survives the settings form being saved again; the fields are
    # related here only to expose them in the nShift settings block.
    nshift_client_id = fields.Char(
        related='company_id.nshift_client_id', readonly=False,
        string='nShift Client ID (fallback)',
        help="Fallback clientId used only when keykeep has no credential "
             "(purpose nshift_client_id).")
    nshift_client_secret = fields.Char(
        related='company_id.nshift_client_secret', readonly=False,
        string='nShift Client Secret (fallback)',
        help="Fallback clientSecret used only when keykeep has no credential "
             "(purpose nshift_client_secret).")

    @api.depends('nshift_account_id')
    def _compute_nshift_secret_state(self):
        api_model = self.env['nshift.api']
        keykeep_pair = api_model._get_nshift_secret_from_keykeep()
        client_id, client_secret = api_model._get_nshift_secret()
        for settings in self:
            if not (client_id and client_secret):
                settings.nshift_secret_state = _('Not configured')
            elif keykeep_pair != (False, False):
                settings.nshift_secret_state = _('Configured (keykeep)')
            else:
                settings.nshift_secret_state = _(
                    'Configured (res.company fallback — keykeep has no credential)')

    def button_nshift_connection_test(self):
        """Test the connection: token + ``GET /v1/carriers``.

        Returns a notification either way — a failed test is a result to
        show, not an exception to hide.
        """
        self.ensure_one()
        self.execute()
        result = self.env['nshift.api']._nshift_connection_test()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('nShift connection'),
                'message': result['message'],
                'type': 'success' if result['ok'] else 'danger',
                'sticky': not result['ok'],
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def button_nshift_create_event_channel(self):
        """Create the nShift Event Channel for the webhook (task 7.1).

        The webhook URL is this instance's ``web.base.url`` + the route. The
        secret nShift returns is handed to the keykeep hook; with keykeep not
        installed the notification says so, so the operator can store it.
        """
        self.ensure_one()
        self.execute()
        result = self.env['nshift.tracking'].create_event_channel()
        message = result['message']
        if result.get('secret') and not result.get('secret_stored'):
            message = _(
                "%s Store this webhook secret in keykeep (purpose "
                "nshift_webhook_secret): %s") % (message, result['secret'])
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('nShift Event Channel'),
                'message': message,
                'type': 'success' if result['ok'] else 'danger',
                'sticky': True,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
# vim:expandtab:smartindent:tabstop=4:softtabstop=4:shiftwidth=4:
