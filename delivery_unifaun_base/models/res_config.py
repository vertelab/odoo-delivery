# -*- coding: utf-8 -*-
##############################################################################
#
#    Odoo, Open Source Enterprise Management Solution, third party addon
#    Copyright (C) 2018 Vertel Sverige AB (<http://vertel.se>).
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
#    along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
##############################################################################
from odoo import models, fields, api, _
from odoo.exceptions import UserError

import logging
_logger = logging.getLogger(__name__)


class ResCompany(models.Model):
    _inherit = 'res.company'

    unifaun_api_key = fields.Char(
        string='Unifaun API-key',
        groups='base.group_system',
        help="Unifaun Online API-key. Used as a fallback when keykeep has no "
             "unifaun_api_key credential. Never written to ir.config_parameter.")
    unifaun_password = fields.Char(
        string='Unifaun Password',
        groups='base.group_system',
        help="Unifaun Online password. Used as a fallback when keykeep has no "
             "unifaun_password credential.")


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    unifaun_apikey = fields.Char(string="API-key", related='company_id.unifaun_api_key', readonly=False)
    unifaun_password = fields.Char(string='Password', related='company_id.unifaun_password', readonly=False)
    unifaun_url = fields.Char(string='URL')
    unifaun_package_contents = fields.Char(string='Package Contents', help="Default package content description.")
    unifaun_receiver_name_method = fields.Selection(string='Receiver Name', selection=[('default', 'Own Name'), ('parent', 'Parent'), ('commercial', 'Commercial Partner')], help="Method for choosing receivers name on shipping labels.")
    unifaun_template_id = fields.Char(string='Template id')
    unifaun_send_email = fields.Boolean(string='Automatic order tracking emails')
    
    def set_values(self):
        res = super(ResConfigSettings, self).set_values()
        icp = self.env['ir.config_parameter'].sudo()
        # Credentials are NOT written to ir.config_parameter: they live in
        # keykeep (system of record) with res.company as the fallback (the
        # related fields above write to res.company).
        icp.set_param('unifaun.url', (self.unifaun_url or '').strip())
        icp.set_param('unifaun.parcel_description', (self.unifaun_package_contents or '').strip())
        icp.set_param('unifaun.receiver_name_method', (self.unifaun_receiver_name_method or 'default').strip())
        icp.set_param('unifaun.templateid', (self.unifaun_template_id or '').strip())
        icp.set_param('unifaun.sendemail', self.unifaun_send_email and '1' or '0')
        return res

    @api.model
    def get_values(self):
        res = super(ResConfigSettings, self).get_values()
        icp = self.env['ir.config_parameter'].sudo()
        res.update({
            'unifaun_url': icp.get_param('unifaun.url', default='https://api.unifaun.com/rs-extapi/v1'),
            'unifaun_package_contents': icp.get_param('unifaun.parcel_description', default='Goods'),
            'unifaun_receiver_name_method': icp.get_param('unifaun.receiver_name_method', default='default'),
            'unifaun_template_id': icp.get_param('unifaun.templateid', default=''),
            'unifaun_send_email': icp.get_param('unifaun.sendemail', default='1') == '1',
        })
        return res

    def unifaun_connection_test(self):
        """Return ``{ok, message}`` after testing the Unifaun credentials.

        Calls the APIConnect REST endpoint ``GET <url>/partners`` with the
        configured Basic-auth pair. A 2xx answer means the credentials are
        valid; 401/403 means they are wrong; anything else is reported as-is.
        The result is also shown as a notification so the button gives
        immediate feedback in the settings form.
        """
        self.ensure_one()
        ok, message = self.env['delivery.carrier']._unifaun_connection_test()
        notif_type = 'success' if ok else 'danger'
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Unifaun connection test'),
                'message': message,
                'type': notif_type,
                'sticky': not ok,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
