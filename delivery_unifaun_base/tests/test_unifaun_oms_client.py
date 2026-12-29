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
"""Order Management API client: JWT caching, 401 retry, no token in logs.

Every outbound request is mocked (Odoo raises ``BlockedRequest`` on a real
outbound request inside a test, which would hang rather than fail).
"""
import logging

from odoo.tests.common import TransactionCase

from odoo.addons.delivery_unifaun_base.models import unifaun_oms as oms_module


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else (
            '' if payload is None else __import__('json').dumps(payload))

    def json(self):
        if self._payload is None:
            raise ValueError('no JSON')
        return self._payload


class OmsRecorder:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def _record(self, method, url, **kwargs):
        self.calls.append({'method': method, 'url': url, 'kwargs': kwargs})
        return self.responses.pop(0) if len(self.responses) > 1 \
            else (self.responses[0] if self.responses else FakeResponse(200, {}))

    def get(self, url, **kwargs):
        return self._record('GET', url, **kwargs)

    def post(self, url, **kwargs):
        return self._record('POST', url, **kwargs)

    def delete(self, url, **kwargs):
        return self._record('DELETE', url, **kwargs)

    def request(self, method, url, **kwargs):
        return self._record(method, url, **kwargs)


class TestUnifaunOmsClient(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.env['ir.config_parameter'].sudo().set_param(
            'unifaun.url', 'https://api.unifaun.com/rs-extapi/v1')
        cls.company.write({
            'unifaun_api_key': 'TESTKEY',
            'unifaun_password': 'TESTSECRET',
        })
        cls.oms = cls.env['unifaun.oms.client']

    def setUp(self):
        super().setUp()
        oms_module.clear_jwt_cache()
        self._recorder = None

    def _patch(self, responses):
        self._recorder = OmsRecorder(responses)
        self.patch(oms_module, 'requests', self._recorder)
        return self._recorder

    # -- JWT --------------------------------------------------------------
    def test_jwt_is_fetched_with_get_and_cached(self):
        rec = self._patch([
            FakeResponse(200, {'token': 'JWT-1'}),
            FakeResponse(200, {'token': 'JWT-2'}),
        ])
        token, error = self.oms._unifaun_jwt(
            'TESTKEY', 'TESTSECRET', self.company.id)
        self.assertEqual(token, 'JWT-1')
        self.assertIsNone(error)
        self.assertEqual(len(rec.calls), 1)
        self.assertEqual(rec.calls[0]['method'], 'GET')
        self.assertTrue(rec.calls[0]['url'].endswith('/sessions/jwt'))

        # Second call hits the cache: no new HTTP call.
        token2, _ = self.oms._unifaun_jwt(
            'TESTKEY', 'TESTSECRET', self.company.id)
        self.assertEqual(token2, 'JWT-1')
        self.assertEqual(len(rec.calls), 1)

    def test_force_refetches_the_jwt(self):
        rec = self._patch([
            FakeResponse(200, {'token': 'JWT-1'}),
            FakeResponse(200, {'token': 'JWT-2'}),
        ])
        self.oms._unifaun_jwt('TESTKEY', 'TESTSECRET', self.company.id)
        token, _ = self.oms._unifaun_jwt(
            'TESTKEY', 'TESTSECRET', self.company.id, force=True)
        self.assertEqual(token, 'JWT-2')
        self.assertEqual(len(rec.calls), 2)

    def test_jwt_failure_returns_an_error(self):
        self._patch([FakeResponse(401, {'error': 'nope'})])
        token, error = self.oms._unifaun_jwt(
            'TESTKEY', 'BAD', self.company.id)
        self.assertIsNone(token)
        self.assertTrue(error)

    # -- request ----------------------------------------------------------
    def test_401_triggers_one_token_refresh_and_retry(self):
        rec = self._patch([
            FakeResponse(200, {'token': 'JWT-1'}),   # first JWT
            FakeResponse(401, None, text=''),        # OMS says token expired
            FakeResponse(200, {'token': 'JWT-2'}),   # refreshed JWT
            FakeResponse(200, {'results': []}),      # the retried call
        ])
        ok, data = self.oms._oms_request(
            'GET', '/webhooks', api_key='TESTKEY', password='TESTSECRET',
            company_id=self.company.id)
        self.assertTrue(ok)
        self.assertEqual(data, {'results': []})
        # 1 jwt + 1 failed request + 1 jwt + 1 retried request
        self.assertEqual(len(rec.calls), 4)

    def test_non_2xx_returns_an_error_without_retry(self):
        rec = self._patch([
            FakeResponse(200, {'token': 'JWT-1'}),
            FakeResponse(500, None, text='boom'),
        ])
        ok, error = self.oms._oms_request(
            'GET', '/webhooks', api_key='TESTKEY', password='TESTSECRET',
            company_id=self.company.id)
        self.assertFalse(ok)
        self.assertIn('500', str(error))
        self.assertEqual(len(rec.calls), 2)

    def test_missing_credentials_short_circuits(self):
        self.company.write({'unifaun_api_key': False, 'unifaun_password': False})
        self.env['ir.config_parameter'].sudo().search(
            [('key', 'like', 'unifaun.')]).unlink()
        ok, error = self.oms._oms_request('GET', '/webhooks')
        self.assertFalse(ok)
        self.assertTrue(error)

    # -- no secrets in logs ------------------------------------------------
    def test_jwt_is_never_logged(self):
        records = []

        class Collector(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage() % record.args
                               if record.args else record.getMessage())

        handler = Collector()
        logger = logging.getLogger(
            'odoo.addons.delivery_unifaun_base.models.unifaun_oms')
        logger.addHandler(handler)
        try:
            self._patch([
                FakeResponse(200, {'token': 'SUPER-SECRET-JWT-VALUE'}),
                FakeResponse(200, {'results': []}),
            ])
            self.oms._oms_request(
                'GET', '/webhooks', api_key='TESTKEY', password='TESTSECRET',
                company_id=self.company.id)
        finally:
            logger.removeHandler(handler)
        joined = '\n'.join(records)
        self.assertNotIn('SUPER-SECRET-JWT-VALUE', joined)
        self.assertNotIn('TESTSECRET', joined)

    # -- webhook create signature ------------------------------------------
    def test_create_webhook_sends_one_subject(self):
        rec = self._patch([
            FakeResponse(200, {'token': 'JWT-1'}),
            FakeResponse(201, {'id': 'wh-1',
                               'signingSecret': 'whsec_abc'}),
        ])
        ok, data = self.oms._oms_create_webhook(
            'https://example.com/hook', 'SHIPMENT_CREATED', ['chan-1'],
            label='Odoo')
        self.assertTrue(ok)
        self.assertEqual(data['id'], 'wh-1')
        body = __import__('json').loads(rec.calls[-1]['kwargs']['data'])
        self.assertEqual(body['subject'], 'SHIPMENT_CREATED')
        self.assertEqual(body['orderChannelIds'], ['chan-1'])
