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
"""Tests for the Unifaun secret hook (keykeep -> res.company -> legacy).

The hook is ``delivery.carrier._get_unifaun_secret()``. It resolves the
(api_key, password) pair:

1. keykeep credential with purpose ``unifaun_api_key`` / ``unifaun_password``
   (the system of record on production),
2. ``res.company.unifaun_api_key`` / ``unifaun_password`` (the settings form
   writes there),
3. a pre-existing ``ir.config_parameter`` row (legacy last resort, with a
   warning) — new values are never written there.

This test mocks the keykeep lookup by patching
``_get_unifaun_secret_from_keykeep`` and exercises the other two layers via
real fields/params.
"""

from odoo.tests.common import TransactionCase


class TestUnifaunSecretHook(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.carrier = cls.env['delivery.carrier'].create({
            'name': 'Unifaun Test Carrier',
            'is_unifaun': True,
            'delivery_type': 'fixed',
            'product_id': cls.env['product.product'].create({
                'name': 'Unifaun Test Delivery Product',
                'type': 'service',
            }).id,
        })
        cls.company = cls.env.company
        # Neutralise any credential that happens to exist in the test DB.
        cls.env['ir.config_parameter'].sudo().search([
            ('key', 'in', ('unifaun.api_key', 'unifaun.passwd')),
        ]).unlink()
        cls.company.write({
            'unifaun_api_key': False,
            'unifaun_password': False,
        })

    # ------------------------------------------------------------------
    # 1. keykeep wins
    # ------------------------------------------------------------------
    def test_keykeep_wins_over_the_fallback(self):
        self.company.write({
            'unifaun_api_key': 'company-key',
            'unifaun_password': 'company-pass',
        })
        self.patch(type(self.carrier), '_get_unifaun_secret_from_keykeep',
                   lambda self: ('kk-key', 'kk-pass'))
        self.assertEqual(
            self.carrier._get_unifaun_secret(), ('kk-key', 'kk-pass'))

    # ------------------------------------------------------------------
    # 2. res.company fallback when keykeep has nothing
    # ------------------------------------------------------------------
    def test_fallback_is_used_when_keykeep_has_nothing(self):
        self.company.write({
            'unifaun_api_key': 'company-key',
            'unifaun_password': 'company-pass',
        })
        self.patch(type(self.carrier), '_get_unifaun_secret_from_keykeep',
                   lambda self: (False, False))
        self.assertEqual(
            self.carrier._get_unifaun_secret(),
            ('company-key', 'company-pass'))

    # ------------------------------------------------------------------
    # 3. legacy ir.config_parameter is read last, with a warning
    # ------------------------------------------------------------------
    def test_legacy_config_parameter_is_read_as_last_resort(self):
        self.env['ir.config_parameter'].sudo().set_param(
            'unifaun.api_key', 'legacy-key')
        self.env['ir.config_parameter'].sudo().set_param(
            'unifaun.passwd', 'legacy-pass')
        self.patch(type(self.carrier), '_get_unifaun_secret_from_keykeep',
                   lambda self: (False, False))
        with self.assertLogs(
                'odoo.addons.delivery_unifaun_base.models.delivery',
                level='WARNING') as logs:
            pair = self.carrier._get_unifaun_secret()
        self.assertEqual(pair, ('legacy-key', 'legacy-pass'))
        self.assertTrue(
            any('ir.config_parameter' in line for line in logs.output),
            'expected a warning about the legacy ir.config_parameter row')

    # ------------------------------------------------------------------
    # 4. nothing configured -> (False, False), not an exception
    # ------------------------------------------------------------------
    def test_returns_false_pair_when_nothing_is_configured(self):
        self.patch(type(self.carrier), '_get_unifaun_secret_from_keykeep',
                   lambda self: (False, False))
        self.assertEqual(
            self.carrier._get_unifaun_secret(), (False, False))

    # ------------------------------------------------------------------
    # 5. set_values does not write the secret into ir.config_parameter
    # ------------------------------------------------------------------
    def test_settings_never_write_the_secret_to_config_parameter(self):
        settings = self.env['res.config.settings'].create({
            'unifaun_apikey': 'new-key',
            'unifaun_password': 'new-pass',
            'unifaun_url': 'https://api.unifaun.com/rs-extapi/v1',
        })
        settings.execute()
        icp = self.env['ir.config_parameter'].sudo()
        self.assertFalse(
            icp.get_param('unifaun.api_key'),
            'unifaun.api_key must not be written to ir.config_parameter')
        self.assertFalse(
            icp.get_param('unifaun.passwd'),
            'unifaun.passwd must not be written to ir.config_parameter')
        self.assertEqual(
            self.env.company.unifaun_api_key, 'new-key',
            'the related settings field must write to res.company')
        self.assertEqual(
            self.env.company.unifaun_password, 'new-pass')
