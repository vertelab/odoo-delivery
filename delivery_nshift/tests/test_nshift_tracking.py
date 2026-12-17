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
"""Tests for nShift tracking: Event Channel, webhook, events and polling
(tasks 7.1–7.4).

Every nShift HTTP call is mocked through ``nshift.api._nshift_send()`` (rule
3). The webhook signature tests call ``verify_signature()`` / the route with
no outbound traffic at all.
"""

import hashlib
import hmac
import json
from datetime import datetime, timedelta

from odoo.tests.common import HttpCase, TransactionCase

from odoo.addons.delivery_nshift.models.nshift_api import (
    PARAM_ACCOUNT_ID,
    PARAM_ENVIRONMENT,
    PARAM_SHIPMENT_CHANNEL_ID,
)

FAKE_CLIENT_ID = 'client-id'
FAKE_CLIENT_SECRET = 'client-secret'
WEBHOOK_SECRET = 'whsec-test-1234'


class FakeResponse:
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
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, *, headers, json=None, params=None, auth=None):
        self.calls.append({
            'method': method, 'url': url, 'headers': dict(headers),
            'json': json, 'params': params, 'auth': auth,
        })
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0] if self.responses else FakeResponse(200, {})


def _future_ms(hours=4):
    return int((datetime.now() + timedelta(hours=hours)).timestamp() * 1000)


class NshiftTrackingCase(TransactionCase):
    """Event Channel creation, signature verification, events and polling."""

    def setUp(self):
        super().setUp()
        self.api = self.env['nshift.api']
        self.tracking = self.env['nshift.tracking']
        self.config = self.env['ir.config_parameter'].sudo()
        self.config.set_param('web.base.url', 'https://test.vertel.se')
        self.config.set_param(PARAM_ACCOUNT_ID, 'acc-123')
        self.config.set_param(PARAM_SHIPMENT_CHANNEL_ID, 'chan-456')
        self.config.set_param(PARAM_ENVIRONMENT, 'STAGING')
        self.patch(type(self.api), '_get_nshift_secret',
                   lambda *a, **kw: (FAKE_CLIENT_ID, FAKE_CLIENT_SECRET))
        self.patch(type(self.api), '_get_nshift_webhook_secret',
                   lambda *a, **kw: WEBHOOK_SECRET)
        self.api._nshift_clear_token()

    def _patch_send(self, responses):
        recorder = NshiftSendRecorder(responses)
        self.patch(type(self.api), '_nshift_send', recorder)
        return recorder

    def _transport(self, **kwargs):
        values = {
            'name': 'TRK-1', 'state': 'booked',
            'shipment_booking_id': 'booking-1',
            'tracker_id': 'tracker-1', 'tracker_status': 'BOOKED',
        }
        values.update(kwargs)
        return self.env['nshift.transport'].create(values)

    # ------------------------------------------------------------------
    # 7.1 Event Channel
    # ------------------------------------------------------------------
    def test_event_channel_is_created_with_topics_and_webhook(self):
        """create_event_channel() POSTs name, topics and the webhook URL."""
        recorder = self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(200, {
                'id': 'chan-1', 'name': 'nShift Go webhook',
                'topics': ['TRACKER', 'SHIPMENT_BOOKING', 'DOCUMENT'],
                'webhook': {'url': 'https://test.vertel.se/nshift/webhook',
                            'secret': 'generated-secret'},
            }),
        ])
        result = self.tracking.create_event_channel()
        self.assertTrue(result['ok'])
        self.assertEqual(result['channel_id'], 'chan-1')
        self.assertEqual(result['secret'], 'generated-secret')
        channel_call = [c for c in recorder.calls
                        if c['url'].endswith('/v1/event-channels')]
        self.assertEqual(len(channel_call), 1)
        self.assertEqual(channel_call[0]['method'], 'POST')
        body = channel_call[0]['json']
        self.assertEqual(sorted(body['topics']),
                         ['DOCUMENT', 'SHIPMENT_BOOKING', 'TRACKER'])
        self.assertEqual(body['webhook']['url'],
                         'https://test.vertel.se/nshift/webhook')
        self.assertIn('name', body)

    def test_event_channel_secret_uses_keykeep_hook(self):
        """The secret is handed to the keykeep write hook, not stored in a field."""
        calls = []

        def fake_store(api, secret):
            calls.append(secret)
            return True

        self.patch(type(self.api), '_store_nshift_webhook_secret', fake_store)
        self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(200, {'id': 'chan-2',
                               'webhook': {'url': 'https://x/nshift/webhook',
                                           'secret': 'generated-secret'}}),
        ])
        result = self.tracking.create_event_channel()
        self.assertTrue(result['secret_stored'])
        self.assertEqual(calls, ['generated-secret'])
        # Never written to ir.config_parameter.
        self.assertFalse(
            self.config.search_count([('value', '=', 'generated-secret')]))

    # ------------------------------------------------------------------
    # 7.2 Signature verification
    # ------------------------------------------------------------------
    def test_valid_signature_is_accepted(self):
        """HMAC-SHA256 over the raw body with the secret verifies."""
        raw = b'{"eventId": "ev-1", "topic": "TRACKER"}'
        signature = hmac.new(
            WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        self.assertTrue(self.tracking.verify_signature(raw, signature))
        self.assertIn('eventId', raw.decode())

    def test_invalid_signature_is_rejected(self):
        """A wrong signature is not accepted."""
        raw = b'{"eventId": "ev-1"}'
        self.assertFalse(self.tracking.verify_signature(raw, 'deadbeef'))
        self.assertFalse(self.tracking.verify_signature(raw, ''))

    def test_missing_signature_is_rejected(self):
        """No signature header is a rejection, never a pass."""
        self.assertFalse(self.tracking.verify_signature(b'{}', None))

    def test_missing_secret_is_rejected(self):
        """No configured secret (keykeep empty) rejects every request."""
        self.patch(type(self.api), '_get_nshift_webhook_secret',
                   lambda *a, **kw: False)
        raw = b'{"eventId": "ev-1"}'
        signature = hmac.new(
            WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        self.assertFalse(self.tracking.verify_signature(raw, signature))

    def test_signature_is_over_the_raw_bytes(self):
        """Re-serialised JSON changes the bytes and fails the HMAC."""
        # Non-canonical formatting (no space after ':' / ',') is what makes
        # the raw bytes differ from json.dumps(json.loads(raw)).
        raw = b'{"eventId":"ev-1","topic":"TRACKER"}'
        signature = hmac.new(
            WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        reserialised = json.dumps(json.loads(raw)).encode()
        self.assertNotEqual(raw, reserialised)
        self.assertFalse(
            self.tracking.verify_signature(reserialised, signature))

    # ------------------------------------------------------------------
    # 7.3 Status from events, idempotently
    # ------------------------------------------------------------------
    def _event(self, event_id='ev-1', status='DISPATCHED', **kwargs):
        values = {
            'eventId': event_id,
            'topic': 'TRACKER',
            'type': 'UPDATE',
            'entityId': 'tracker-1',
            'entityType': 'TRACKER',
            'occurredAt': '2026-01-22T10:30:00Z',
            'status': status,
        }
        values.update(kwargs)
        return values

    def test_dispatched_event_updates_status(self):
        """A DISPATCHED tracker event updates the booking."""
        transport = self._transport()
        result = self.tracking.process_event(self._event(status='DISPATCHED'))
        self.assertTrue(result['processed'])
        self.assertEqual(transport.tracker_status, 'DISPATCHED')

    def test_delivered_event_updates_status(self):
        transport = self._transport()
        self.tracking.process_event(self._event(event_id='ev-2',
                                                status='DELIVERED'))
        self.assertEqual(transport.tracker_status, 'DELIVERED')

    def test_void_event_closes_the_booking(self):
        transport = self._transport()
        self.tracking.process_event(self._event(event_id='ev-3', status='VOID'))
        self.assertEqual(transport.tracker_status, 'VOID')
        self.assertEqual(transport.state, 'voided')

    def test_duplicate_event_is_ignored(self):
        """The same eventId twice changes the status only the first time."""
        transport = self._transport()
        first = self.tracking.process_event(self._event(event_id='ev-dup',
                                                        status='DISPATCHED'))
        self.assertTrue(first['processed'])
        second = self.tracking.process_event(self._event(event_id='ev-dup',
                                                         status='DELIVERED'))
        self.assertFalse(second['processed'])
        self.assertEqual(second['reason'], 'duplicate event')
        self.assertEqual(transport.tracker_status, 'DISPATCHED')
        self.assertEqual(
            self.env['nshift.event'].search_count([('event_id', '=', 'ev-dup')]),
            1)

    def test_event_with_same_status_is_a_noop(self):
        """An event whose status is already set changes nothing."""
        transport = self._transport(tracker_status='BOOKED')
        result = self.tracking.process_event(
            self._event(event_id='ev-noop', status='BOOKED'))
        self.assertTrue(result['processed'])
        self.assertEqual(transport.tracker_status, 'BOOKED')

    def test_event_for_unknown_tracker_is_recorded_not_applied(self):
        """An event for an unknown entity is recorded but changes no booking."""
        self.tracking.process_event(
            self._event(event_id='ev-orphan', status='DISPATCHED',
                        entityId='unknown-tracker'))
        event = self.env['nshift.event'].search(
            [('event_id', '=', 'ev-orphan')], limit=1)
        self.assertTrue(event)
        self.assertFalse(event.transport_id)
        self.assertFalse(event.status_applied)

    def test_event_without_event_id_is_ignored(self):
        payload = self._event(event_id=None, status='DISPATCHED')
        payload.pop('eventId')
        result = self.tracking.process_event(payload)
        self.assertFalse(result['processed'])

    # ------------------------------------------------------------------
    # 7.4 Polling
    # ------------------------------------------------------------------
    def test_poll_updates_status_and_link(self):
        """poll_tracker() GETs /v1/trackers/{id} and updates the status."""
        transport = self._transport(tracker_status='BOOKED', serial='6250197719')
        recorder = self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(200, {'id': 'tracker-1', 'status': 'DELIVERED'}),
        ])
        result = self.tracking.poll_tracker(transport)
        self.assertTrue(result['changed'])
        self.assertEqual(transport.tracker_status, 'DELIVERED')
        self.assertTrue(transport.tracking_link)
        self.assertIn('6250197719', transport.tracking_link)
        tracker_call = [c for c in recorder.calls
                        if '/v1/trackers/tracker-1' in c['url']]
        self.assertEqual(len(tracker_call), 1)
        self.assertEqual(tracker_call[0]['method'], 'GET')

    def test_poll_without_change_reports_no_change(self):
        """The same status keeps the record and says so."""
        transport = self._transport(tracker_status='DISPATCHED')
        self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(200, {'id': 'tracker-1', 'status': 'DISPATCHED'}),
        ])
        result = self.tracking.poll_tracker(transport)
        self.assertFalse(result['changed'])
        self.assertIn('No change', result['message'])
        self.assertEqual(transport.tracker_status, 'DISPATCHED')


class NshiftWebhookRouteCase(HttpCase):
    """The HTTP webhook route: valid signature accepted, invalid rejected."""

    def setUp(self):
        super().setUp()
        self.api = self.env['nshift.api']
        self.config = self.env['ir.config_parameter'].sudo()
        self.config.set_param(PARAM_ACCOUNT_ID, 'acc-123')
        self.patch(type(self.api), '_get_nshift_webhook_secret',
                   lambda *a, **kw: WEBHOOK_SECRET)

    def test_webhook_rejects_invalid_signature(self):
        """An unsigned request is answered 401 and changes nothing."""
        transport = self.env['nshift.transport'].create({
            'name': 'WHOOK-1', 'state': 'booked', 'tracker_id': 'tracker-w1',
            'shipment_booking_id': 'booking-w1', 'tracker_status': 'BOOKED',
        })
        body = json.dumps({
            'eventId': 'ev-w-invalid', 'topic': 'TRACKER', 'type': 'UPDATE',
            'entityId': 'tracker-w1', 'status': 'DELIVERED',
        })
        response = self.url_open(
            '/nshift/webhook', data=body.encode(),
            headers={'Content-Type': 'application/json',
                     'X-Nshift-Signature': 'not-a-valid-signature'},
        )
        self.assertEqual(response.status_code, 401)
        transport.invalidate_recordset()
        self.assertEqual(transport.tracker_status, 'BOOKED')
