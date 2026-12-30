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
    unifaun_webhook_secret = fields.Char(
        string='Unifaun Webhook Secret',
        groups='base.group_system',
        help="HMAC signing secret (signingSecret, whsec_...) for the Unifaun "
             "webhook. Fallback when keykeep has no unifaun_webhook_secret "
             "credential. Never written to ir.config_parameter.")
    unifaun_webhook_token = fields.Char(
        string='Unifaun Webhook Token',
        compute='_compute_unifaun_webhook_token',
        help="Token used in the webhook endpoint path (mirrors the config row).")

    def _compute_unifaun_webhook_token(self):
        Config = self.env['unifaun.webhook.config'].sudo()
        for company in self:
            config = Config.search([('company_id', '=', company.id)], limit=1)
            company.unifaun_webhook_token = config.token or False

    def _get_unifaun_webhook_secret(self):
        """Return the webhook signing secret, or ``None``.

        Resolution order (mirrors the API-key hook):

        1. keykeep — the system of record on production, credential with
           purpose ``unifaun_webhook_secret``.
        2. ``res.company.unifaun_webhook_secret`` — fallback for stage/dev.

        Deliberately **no** ``ir.config_parameter`` fallback: the webhook is
        new, so there is no legacy row to keep working.
        """
        self.ensure_one()
        keykeep_secret = self._get_unifaun_webhook_secret_from_keykeep()
        if keykeep_secret:
            return keykeep_secret
        secret = (self.unifaun_webhook_secret or '').strip()
        return secret or None

    def _get_unifaun_webhook_secret_from_keykeep(self):
        """The keykeep signing secret, or ``None``."""
        if 'keykeep.credential' not in self.env:
            return None
        credential = self.env['keykeep.credential'].sudo().search(
            [('purpose', '=', 'unifaun_webhook_secret')], limit=1)
        if not credential:
            return None
        try:
            value = credential._read_encrypted('key_value', system=True)
        except Exception:  # noqa: BLE001 - a broken credential must not crash
            _logger.warning(
                "Could not read the Unifaun webhook secret from keykeep.",
                exc_info=True)
            return None
        return (value or '').strip() or None


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    unifaun_apikey = fields.Char(string="API-key", related='company_id.unifaun_api_key', readonly=False)
    unifaun_password = fields.Char(string='Password', related='company_id.unifaun_password', readonly=False)
    unifaun_url = fields.Char(string='URL')
    unifaun_package_contents = fields.Char(string='Package Contents', help="Default package content description.")
    unifaun_receiver_name_method = fields.Selection(string='Receiver Name', selection=[('default', 'Own Name'), ('parent', 'Parent'), ('commercial', 'Commercial Partner')], help="Method for choosing receivers name on shipping labels.")
    unifaun_template_id = fields.Char(string='Template id')
    unifaun_send_email = fields.Boolean(string='Automatic order tracking emails')
    unifaun_test_mode = fields.Boolean(
        string='Test mode (redirect notifications)',
        help="Send all booking notifications to the test phone and e-mail "
             "below instead of the recipient. The booking itself is real, so "
             "use this when testing against a live Unifaun account.")
    unifaun_test_phone = fields.Char(
        string='Test phone',
        help="Overrides the recipient's phone, mobile and sms when test mode "
             "is on.")
    unifaun_test_email = fields.Char(
        string='Test e-mail',
        help="Overrides the recipient's e-mail when test mode is on.")
    unifaun_webhook_endpoint = fields.Char(
        string='Webhook endpoint', readonly=True,
        help="The URL to give Unifaun (Order Management → Webhooks).")
    unifaun_webhook_id = fields.Char(
        string='Webhook id', help="The webhook id in Unifaun.")
    unifaun_webhook_active = fields.Boolean(
        string='Webhook active', help="A webhook is registered in Unifaun.")
    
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
        icp.set_param('unifaun.test_mode', self.unifaun_test_mode and '1' or '0')
        icp.set_param('unifaun.test_phone', (self.unifaun_test_phone or '').strip())
        icp.set_param('unifaun.test_email', (self.unifaun_test_email or '').strip())
        return res

    @api.model
    def get_values(self):
        res = super(ResConfigSettings, self).get_values()
        icp = self.env['ir.config_parameter'].sudo()
        config = self.env['unifaun.webhook.config'].sudo().search(
            [('company_id', '=', self.env.company.id)], limit=1)
        res.update({
            'unifaun_url': icp.get_param('unifaun.url', default='https://api.unifaun.com/rs-extapi/v1'),
            'unifaun_package_contents': icp.get_param('unifaun.parcel_description', default='Goods'),
            'unifaun_receiver_name_method': icp.get_param('unifaun.receiver_name_method', default='default'),
            'unifaun_template_id': icp.get_param('unifaun.templateid', default=''),
            'unifaun_send_email': icp.get_param('unifaun.sendemail', default='1') == '1',
            'unifaun_test_mode': icp.get_param('unifaun.test_mode', default='0') == '1',
            'unifaun_test_phone': icp.get_param('unifaun.test_phone', default=''),
            'unifaun_test_email': icp.get_param('unifaun.test_email', default=''),
            'unifaun_webhook_endpoint': config._get_endpoint_url() if config else False,
            'unifaun_webhook_id': ','.join(
                w.webhook_id for w in config.webhook_ids if w.webhook_id
            ) if config else False,
            'unifaun_webhook_active': bool(config and config.webhook_ids),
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

    # ------------------------------------------------------------------
    # Webhook buttons (Unifaun Order Management API)
    # ------------------------------------------------------------------
    def _get_webhook_config(self):
        self.ensure_one()
        return self.env['unifaun.webhook.config']._get_for_company(self.env.company)

    def _notify(self, title, message, notif_type='info', sticky=False):
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': title,
                'message': message,
                'type': notif_type,
                'sticky': sticky,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def unifaun_webhook_create(self):
        """Create one Unifaun webhook per configured subject.

        The Order Management API takes a single ``subject`` per webhook and
        returns a per-webhook ``signingSecret``, so four subjects means four
        webhooks.
        """
        self.ensure_one()
        config = self._get_webhook_config()
        Oms = self.env['unifaun.oms.client']
        ok, channels = Oms._oms_list_order_channels()
        if not ok:
            raise UserError(_(
                "Could not read the Unifaun order channels: %s") % channels)
        channel_id = self._pick_order_channel(channels)
        if not channel_id:
            raise UserError(_(
                "No Unifaun order channel found. Create one in Unifaun "
                "(Order management → Order channels → Create order channel → "
                "Custom integration) and try again."))

        config.write({'order_channel_ids': channel_id})
        url = config._get_endpoint_url()
        label = self.env.company.name
        created, failed = [], []
        for subject in config._get_subject_list():
            ok, result = Oms._oms_create_webhook(url, subject, [channel_id], label)
            if not ok:
                failed.append("%s: %s" % (subject, result))
                continue
            config.write({'webhook_ids': [(0, 0, {
                'subject': subject,
                'webhook_id': result.get('id'),
                'signing_secret': result.get('signingSecret'),
                'label': label,
            })]})
            created.append("%s=%s" % (subject, result.get('id')))
        if failed:
            return self._notify(
                _('Unifaun webhooks'),
                _("%s created, %s failed: %s") % (
                    len(created), len(failed), '; '.join(failed)),
                notif_type='danger', sticky=True)
        return self._notify(
            _('Unifaun webhooks'),
            _("Created %s webhooks.") % len(created), notif_type='success')

    def unifaun_webhook_test(self):
        """Ask Unifaun to deliver a test event to every stored webhook."""
        self.ensure_one()
        config = self._get_webhook_config()
        Oms = self.env['unifaun.oms.client']
        webhooks = config.webhook_ids.filtered('webhook_id')
        if not webhooks:
            return self._notify(
                _('Unifaun webhooks'), _("No webhooks to test."),
                notif_type='warning')
        results = []
        for webhook in webhooks:
            ok, result = Oms._oms_test_webhook(webhook.webhook_id)
            results.append("%s: %s" % (
                webhook.subject,
                _("sent") if ok else result))
        return self._notify(
            _('Unifaun webhooks'), '; '.join(results), notif_type='info')

    def unifaun_webhook_delete(self):
        """Delete every stored webhook in Unifaun and forget it locally."""
        self.ensure_one()
        config = self._get_webhook_config()
        Oms = self.env['unifaun.oms.client']
        removed, failed = [], []
        for webhook in config.webhook_ids:
            if webhook.webhook_id:
                ok, result = Oms._oms_delete_webhook(webhook.webhook_id)
                if not ok:
                    failed.append("%s: %s" % (webhook.subject, result))
                    continue
            removed.append(webhook.subject)
        if failed:
            return self._notify(
                _('Unifaun webhooks'),
                _("Deleted %s, failed: %s") % (
                    len(removed), '; '.join(failed)),
                notif_type='danger', sticky=True)
        config.write({'webhook_ids': [(5, 0, 0)]})
        return self._notify(
            _('Unifaun webhooks'),
            _("Deleted %s webhooks.") % len(removed), notif_type='success')

    def _pick_order_channel(self, channels):
        """The channel named 'Odoo', else the first enabled custom channel."""
        results = (channels or {}).get('results') or channels or []
        if isinstance(results, dict):
            results = [results]
        for channel in results:
            if (channel.get('name') or '').strip().lower() == 'odoo':
                return channel.get('id')
        for channel in results:
            if channel.get('isEnabled') and (
                    channel.get('integration') or '') == 'custom':
                return channel.get('id')
        return False
