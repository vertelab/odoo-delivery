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
"""Tests for nShift configuration, token caching and the connection test.

EVERY nShift call is mocked: ``nshift.api._nshift_send()`` — the single
transport seam — is replaced by a recorder that answers from a list of canned
responses. Odoo's test framework raises ``BlockedRequest`` on any real
outbound request and retries the test forever, so a test that reached the
network would hang rather than fail (rule 3).
"""

from datetime import datetime, timedelta

from odoo.tests.common import TransactionCase

from odoo.addons.delivery_nshift.models.nshift_api import (
    PARAM_ACCOUNT_ID,
    PARAM_ENVIRONMENT,
    PARAM_SHIPMENT_CHANNEL_ID,
)

FAKE_CLIENT_ID = 'client-id'
FAKE_CLIENT_SECRET = 'client-secret'


class FakeResponse:
    """The ``requests.Response`` surface the nShift client actually uses."""

    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = '' if payload is None else str(payload)
        self.content = b'' if payload is None else b'1'

    def json(self):
        if self._payload is None:
            raise ValueError('no JSON in this response')
        return self._payload


class NshiftSendRecorder:
    """Stand-in for ``nshift.api._nshift_send()``.

    ``responses`` is consumed in order; the last one repeats when the list
    runs out. ``calls`` records every request so a test can assert on what was
    actually sent — including the absence of a credential in the body.
    """

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, *, headers, json=None, params=None, auth=None):
        self.calls.append({
            'method': method,
            'url': url,
            'headers': dict(headers),
            'json': json,
            'params': params,
            'auth': auth,
        })
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0] if self.responses else FakeResponse(200, {})


def _future_ms(hours=4):
    return int((datetime.now() + timedelta(hours=hours)).timestamp() * 1000)


def _past_ms(hours=1):
    return int((datetime.now() - timedelta(hours=hours)).timestamp() * 1000)


class NshiftConfigurationCase(TransactionCase):
    """Settings, secret hook and connection test against a mocked API."""

    def setUp(self):
        super().setUp()
        self.api = self.env['nshift.api']
        self.config = self.env['ir.config_parameter'].sudo()
        # Non-secret configuration.
        self.config.set_param(PARAM_ACCOUNT_ID, 'acc-123')
        self.config.set_param(PARAM_SHIPMENT_CHANNEL_ID, 'chan-456')
        self.config.set_param(PARAM_ENVIRONMENT, 'STAGING')
        # The secret hook: keykeep is the production store and is not
        # installed here, so the pair is supplied through the hook.
        self.patch_secret(FAKE_CLIENT_ID, FAKE_CLIENT_SECRET)
        self.api._nshift_clear_token()

    def patch_secret(self, client_id, client_secret):
        """Point the secret hook at a fixed pair for this test."""
        self.patch(type(self.api), '_get_nshift_secret',
                   lambda *a, **kw: (client_id, client_secret))

    def patch_send(self, responses):
        """Replace the transport seam with a recorder and return it."""
        recorder = NshiftSendRecorder(responses)
        self.patch(type(self.api), '_nshift_send', recorder)
        return recorder

    # ------------------------------------------------------------------
    # 2.1 Settings
    # ------------------------------------------------------------------
    def test_settings_fields_store_in_config_parameters(self):
        """account-id, shipment-channel-id and environment persist."""
        settings = self.env['res.config.settings'].create({
            'nshift_account_id': 'acc-999',
            'nshift_shipment_channel_id': 'chan-999',
            'nshift_environment': 'PRODUCTION',
        })
        settings.set_values()
        self.assertEqual(self.config.get_param(PARAM_ACCOUNT_ID), 'acc-999')
        self.assertEqual(self.config.get_param(PARAM_SHIPMENT_CHANNEL_ID), 'chan-999')
        self.assertEqual(self.config.get_param(PARAM_ENVIRONMENT), 'PRODUCTION')
        self.assertEqual(self.api._get_account_id(), 'acc-999')
        self.assertEqual(self.api._get_shipment_channel_id(), 'chan-999')
        self.assertEqual(self.api._get_environment(), 'PRODUCTION')

    def test_settings_expose_no_secret_field(self):
        """Only the non-secret settings fields exist; no field stores a secret."""
        settings = self.env['res.config.settings']
        nshift_fields = {name: settings._fields[name] for name in settings._fields
                         if name.startswith('nshift_')}
        # The complete set of nShift settings fields — a new one must be a
        # deliberate edit of this test, and must not be a secret field.
        self.assertEqual(
            set(nshift_fields),
            {'nshift_account_id', 'nshift_shipment_channel_id', 'nshift_environment',
             'nshift_secret_state'},
        )
        for name, field in nshift_fields.items():
            self.assertFalse(
                getattr(field, 'config_parameter', None) and 'secret' in name,
                '%s must not be stored in ir.config_parameter' % name,
            )
        # The credential state field is read-only: a secret cannot be typed in.
        self.assertTrue(nshift_fields['nshift_secret_state'].readonly)

    def test_secret_state_reports_missing_credentials(self):
        """The compute field says 'Not configured' when the hook returns nothing."""
        self.patch_secret(False, False)
        settings = self.env['res.config.settings'].create({'nshift_account_id': 'acc-123'})
        self.assertIn('Not configured', settings.nshift_secret_state)

    def test_secret_state_reports_configured_credentials(self):
        """The compute field says 'Configured' when keykeep has the pair."""
        settings = self.env['res.config.settings'].create({'nshift_account_id': 'acc-123'})
        self.assertIn('Configured', settings.nshift_secret_state)

    # ------------------------------------------------------------------
    # 2.2 Token fetch and cache
    # ------------------------------------------------------------------
    def test_token_is_fetched_with_client_credentials_and_cached(self):
        """POST /v1/accounts/{id}/tokens with Basic auth; the token is reused."""
        recorder = self.patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms(),
                               'tokenType': 'Bearer'}),
        ])
        token = self.api._nshift_get_token()
        token_again = self.api._nshift_get_token()
        self.assertEqual(token, 'tok-1')
        self.assertEqual(token_again, 'tok-1')
        self.assertEqual(len(recorder.calls), 1, "the cached token must be reused")
        first = recorder.calls[0]
        self.assertEqual(first['method'], 'POST')
        self.assertEqual(first['url'],
                         'https://api.nshiftgo.com/v1/accounts/acc-123/tokens')
        self.assertEqual(first['json'], {'grantType': 'client_credentials'})
        self.assertEqual(first['auth'], (FAKE_CLIENT_ID, FAKE_CLIENT_SECRET))
        self.assertNotIn('Authorization', first['headers'])
        # The credential must never appear in the body.
        self.assertNotIn(FAKE_CLIENT_SECRET, str(first['json']))

    def test_token_is_cached_with_expires_at(self):
        """The cache holds the token and its expiresAt (milliseconds)."""
        expires_at = _future_ms()
        self.patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': expires_at}),
        ])
        self.api._nshift_get_token()
        cached_token, cached_expires = self.api._nshift_cached_token()
        self.assertEqual(cached_token, 'tok-1')
        self.assertEqual(cached_expires, expires_at)

    # ------------------------------------------------------------------
    # 2.3 Proactive renewal
    # ------------------------------------------------------------------
    def test_expired_token_is_renewed(self):
        """A token whose expiresAt has passed is replaced before the call."""
        recorder = self.patch_send([
            FakeResponse(200, {'accessToken': 'tok-old', 'expiresAt': _past_ms()}),
            FakeResponse(200, {'accessToken': 'tok-new', 'expiresAt': _future_ms()}),
        ])
        self.api._nshift_get_token()
        renewed = self.api._nshift_get_token()
        self.assertEqual(renewed, 'tok-new')
        self.assertEqual(len(recorder.calls), 2)

    def test_token_within_expiry_margin_is_renewed(self):
        """A token expiring inside the safety margin is renewed, not reused."""
        recorder = self.patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms(hours=0.01)}),
            FakeResponse(200, {'accessToken': 'tok-2', 'expiresAt': _future_ms()}),
        ])
        self.api._nshift_get_token()
        renewed = self.api._nshift_get_token()
        self.assertEqual(renewed, 'tok-2')
        self.assertEqual(len(recorder.calls), 2)

    def test_valid_token_is_not_renewed(self):
        """A token that is still valid for a while costs no extra call."""
        recorder = self.patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms(hours=1)}),
        ])
        self.api._nshift_get_token()
        self.api._nshift_get_token()
        self.assertEqual(len(recorder.calls), 1)

    # ------------------------------------------------------------------
    # 2.4 Connection test
    # ------------------------------------------------------------------
    def test_connection_test_success(self):
        """A good token plus GET /v1/carriers reports success."""
        recorder = self.patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(200, [{'carrierId': 'POSTNORD_SE', 'name': 'PostNord'},
                               {'carrierId': 'DHL_SE', 'name': 'DHL'}]),
        ])
        result = self.api._nshift_connection_test()
        self.assertTrue(result['ok'])
        self.assertIn('2 carrier', result['message'])
        self.assertEqual(len(result['carriers']), 2)
        self.assertEqual(recorder.calls[1]['method'], 'GET')
        self.assertEqual(recorder.calls[1]['url'],
                         'https://api.nshiftgo.com/v1/carriers')
        self.assertEqual(recorder.calls[1]['headers']['Authorization'], 'Bearer tok-1')

    def test_connection_test_missing_account_id(self):
        """A missing account-id names the setting that is wrong."""
        self.config.set_param(PARAM_ACCOUNT_ID, '')
        recorder = self.patch_send([FakeResponse(200, {})])
        result = self.api._nshift_connection_test()
        self.assertFalse(result['ok'])
        self.assertIn('account-id', result['message'])
        self.assertEqual(recorder.calls, [])

    def test_connection_test_missing_credentials(self):
        """A missing clientId/clientSecret names the keykeep credentials."""
        self.patch_secret(False, False)
        recorder = self.patch_send([FakeResponse(200, {})])
        result = self.api._nshift_connection_test()
        self.assertFalse(result['ok'])
        self.assertIn('clientId', result['message'])
        self.assertEqual(recorder.calls, [])

    def test_connection_test_rejected_credentials(self):
        """A 401 from the token endpoint reports invalid credentials."""
        self.patch_send([FakeResponse(401, {'message': 'invalid_client'})])
        result = self.api._nshift_connection_test()
        self.assertFalse(result['ok'])
        self.assertIn('401', result['message'])
        self.assertIn('credentials', result['message'])

    def test_connection_test_api_error(self):
        """A 500 from GET /v1/carriers reports the status and detail."""
        self.patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(500, {'message': 'boom'}),
        ])
        result = self.api._nshift_connection_test()
        self.assertFalse(result['ok'])
        self.assertIn('500', result['message'])
        self.assertIn('boom', result['message'])

    def test_connection_test_button_returns_notification(self):
        """The settings button turns the result into a notification."""
        self.patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(200, [{'carrierId': 'POSTNORD_SE', 'name': 'PostNord'}]),
        ])
        settings = self.env['res.config.settings'].create({
            'nshift_account_id': 'acc-123',
            'nshift_shipment_channel_id': 'chan-456',
            'nshift_environment': 'STAGING',
        })
        action = settings.button_nshift_connection_test()
        self.assertEqual(action['tag'], 'display_notification')
        self.assertEqual(action['params']['type'], 'success')

    def test_settings_view_loads(self):
        """The settings block renders the nShift fields and the test button."""
        view = self.env.ref('delivery_nshift.res_config_settings_view_form')
        arch = view._get_combined_arch()
        field_names = {node.get('name') for node in arch.iter('field')}
        for name in ('nshift_account_id', 'nshift_shipment_channel_id',
                     'nshift_environment', 'nshift_secret_state'):
            self.assertIn(name, field_names)
        buttons = {node.get('name') for node in arch.iter('button')}
        self.assertIn('button_nshift_connection_test', buttons)

    def test_expired_token_retry_after_401(self):
        """A 401 mid-call drops the token and retries once with a fresh one."""
        recorder = self.patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(401, {'message': 'token expired'}),
            FakeResponse(200, {'accessToken': 'tok-2', 'expiresAt': _future_ms()}),
            FakeResponse(200, {'items': [{'carrierId': 'POSTNORD_SE'}]}),
        ])
        carriers = self.api._nshift_get_carriers()
        self.assertEqual(carriers, [{'carrierId': 'POSTNORD_SE'}])
        self.assertEqual(len(recorder.calls), 4)
        self.assertEqual(recorder.calls[3]['headers']['Authorization'], 'Bearer tok-2')
