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
#    along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
##############################################################################
"""Webhook configuration: secret resolution, per-subject rows, access.

The project rule is that a secret lives in keykeep or in a ``res.company``
field — never in ``ir.config_parameter``. The webhook secret is new, so there
is no legacy ``ir.config_parameter`` fallback at all.
"""
from odoo.tests.common import TransactionCase


class TestUnifaunWebhookConfig(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.Config = cls.env['unifaun.webhook.config']
        cls.Webhook = cls.env['unifaun.webhook']

    def setUp(self):
        super().setUp()
        self.company.write({'unifaun_webhook_secret': False})
        # No secret may leak in from an unrelated row.
        self.env['ir.config_parameter'].sudo().search([
            ('key', 'like', 'unifaun_webhook_secret'),
        ]).unlink()

    # -- one config per company -------------------------------------------
    def test_config_is_unique_per_company(self):
        config = self.Config._get_for_company(self.company)
        self.assertEqual(config.company_id, self.company)
        same = self.Config._get_for_company(self.company)
        self.assertEqual(config, same)

    # -- secret resolution -------------------------------------------------
    def test_company_secret_is_used_when_keykeep_is_empty(self):
        self.company.write({'unifaun_webhook_secret': 'whsec_from_company'})
        self.assertEqual(
            self.company._get_unifaun_webhook_secret(), 'whsec_from_company')

    def test_no_secret_returns_none(self):
        self.assertIsNone(self.company._get_unifaun_webhook_secret())

    def test_secret_is_not_read_from_ir_config_parameter(self):
        """The webhook secret must never come from ir.config_parameter."""
        self.env['ir.config_parameter'].sudo().set_param(
            'unifaun_webhook_secret', 'whsec_from_icp')
        self.assertIsNone(self.company._get_unifaun_webhook_secret())
        self.env['ir.config_parameter'].sudo().search(
            [('key', '=', 'unifaun_webhook_secret')]).unlink()

    def test_keykeep_wins_over_company_field(self):
        self.company.write({'unifaun_webhook_secret': 'whsec_from_company'})
        self.patch(
            type(self.company), '_get_unifaun_webhook_secret_from_keykeep',
            lambda self: 'whsec_from_keykeep')
        self.assertEqual(
            self.company._get_unifaun_webhook_secret(), 'whsec_from_keykeep')

    def test_keykeep_missing_keykeep_model_is_safe(self):
        """keykeep is not installed everywhere — the hook must not crash."""
        if 'keykeep.credential' not in self.env:
            self.assertIsNone(
                self.company._get_unifaun_webhook_secret_from_keykeep())

    # -- per-subject webhooks ----------------------------------------------
    def test_four_subjects_are_four_webhooks(self):
        config = self.Config._get_for_company(self.company)
        config.write({'webhook_ids': [(5, 0, 0)]})
        for subject in ('SHIPMENT_CREATED', 'ORDER_CREATED',
                        'ORDER_UPDATED', 'ORDER_DELETED'):
            self.Webhook.create({
                'config_id': config.id,
                'subject': subject,
                'webhook_id': 'wh-%s' % subject,
                'signing_secret': 'whsec_%s' % subject,
            })
        self.assertEqual(len(config.webhook_ids), 4)
        secrets = config._get_all_secrets()
        self.assertEqual(len(secrets), 4)

    def test_webhook_secret_field_is_system_only(self):
        field = self.Webhook._fields['signing_secret']
        self.assertEqual(str(field.groups), 'base.group_system')

    def test_company_secret_field_is_system_only(self):
        field = self.env['res.company']._fields['unifaun_webhook_secret']
        self.assertEqual(str(field.groups), 'base.group_system')

    # -- order channel pick -------------------------------------------------
    def test_order_channel_prefers_the_odoo_channel(self):
        Settings = self.env['res.config.settings']
        channels = {'results': [
            {'id': 'other', 'name': 'Shopify', 'isEnabled': True,
             'integration': 'custom'},
            {'id': 'odoo-chan', 'name': 'Odoo', 'isEnabled': True,
             'integration': 'custom'},
        ]}
        self.assertEqual(
            Settings._pick_order_channel(channels), 'odoo-chan')

    def test_order_channel_falls_back_to_enabled_custom(self):
        Settings = self.env['res.config.settings']
        channels = {'results': [
            {'id': 'disabled', 'name': 'Old', 'isEnabled': False,
             'integration': 'custom'},
            {'id': 'custom-1', 'name': 'Custom', 'isEnabled': True,
             'integration': 'custom'},
        ]}
        self.assertEqual(
            Settings._pick_order_channel(channels), 'custom-1')

    def test_no_order_channel_returns_false(self):
        Settings = self.env['res.config.settings']
        self.assertFalse(
            Settings._pick_order_channel({'results': []}))
