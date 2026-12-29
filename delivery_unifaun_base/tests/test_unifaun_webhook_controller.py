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
"""Webhook endpoint + event processing.

The controller itself is exercised through ``HttpCase``-free helpers: the
route logic is thin, and what matters is the contract

* unknown company/token  -> 404 (no secret touched)
* no configured secret   -> 401
* a signature that matches **any** active webhook secret -> accepted
* valid signature         -> 200, also for test/unmatched/unknown
* duplicate event_id      -> 200, no second row, no side effects

Tests drive ``unifaun.webhook.event._process_payload()`` for the event logic
and ``verify_signature()`` for the signature check (see
``test_unifaun_webhook_signature``).
"""
import hashlib
import hmac

from odoo.tests.common import TransactionCase


def sign(secret, timestamp, body):
    return 'sha256=' + hmac.new(
        secret.encode(), timestamp.encode() + b'.' + body,
        hashlib.sha256).hexdigest()


class TestUnifaunWebhookEvents(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.config = cls.env['unifaun.webhook.config']._get_for_company(
            cls.company)
        cls.webhook = cls.env['unifaun.webhook'].create({
            'config_id': cls.config.id,
            'subject': 'SHIPMENT_CREATED',
            'webhook_id': 'wh-test-1',
            'signing_secret': 'whsec_test_secret_one',
        })
        cls.webhook2 = cls.env['unifaun.webhook'].create({
            'config_id': cls.config.id,
            'subject': 'ORDER_CREATED',
            'webhook_id': 'wh-test-2',
            'signing_secret': 'whsec_test_secret_two',
        })

    def _payload(self, event_id, subject='SHIPMENT_CREATED', data=None):
        return {
            'id': event_id,
            'subject': subject,
            'timestamp': '2026-12-29T10:00:00Z',
            'webhook_id': 'wh-test-1',
            'data': data or {},
        }

    # -- secrets ---------------------------------------------------------
    def test_all_secrets_are_returned(self):
        secrets = self.config._get_all_secrets()
        self.assertIn('whsec_test_secret_one', secrets)
        self.assertIn('whsec_test_secret_two', secrets)

    def test_signature_verifies_against_second_webhook_secret(self):
        """The subject is unknown before the check — try every secret."""
        from odoo.addons.delivery_unifaun_base.models.unifaun_webhook import (
            verify_signature)
        body = b'{"id":"evt_1","subject":"ORDER_CREATED"}'
        ts = '1798538478'
        sig = sign('whsec_test_secret_two', ts, body)
        self.assertTrue(any(
            verify_signature(secret, ts, body, sig)
            for secret in self.config._get_all_secrets()))

    # -- test events ------------------------------------------------------
    def test_test_event_is_stored_and_touches_no_picking(self):
        event = self.env['unifaun.webhook.event']._process_payload(
            self.config, self._payload('evt_test_1', data={'test': True}))
        self.assertTrue(event)
        self.assertEqual(event.status, 'test')
        self.assertFalse(event.picking_id)

    # -- matching ---------------------------------------------------------
    def test_unmatched_order_is_stored_and_not_an_error(self):
        event = self.env['unifaun.webhook.event']._process_payload(
            self.config, self._payload(
                'evt_unmatched', data={'orderNo': 'NO/SUCH/PICKING'}))
        self.assertEqual(event.status, 'unmatched')
        self.assertEqual(event.picking_name, False)

    def test_order_events_are_recorded_without_side_effects(self):
        for subject in ('ORDER_CREATED', 'ORDER_UPDATED', 'ORDER_DELETED'):
            event = self.env['unifaun.webhook.event']._process_payload(
                self.config, self._payload(
                    'evt_%s' % subject, subject=subject))
            self.assertEqual(event.status, 'processed')
            self.assertFalse(event.picking_id)

    def test_unknown_subject_is_stored(self):
        event = self.env['unifaun.webhook.event']._process_payload(
            self.config, self._payload(
                'evt_unknown', subject='SOMETHING_NEW'))
        self.assertEqual(event.status, 'unknown')

    # -- dedupe -----------------------------------------------------------
    def test_duplicate_event_is_absorbed(self):
        payload = self._payload('evt_dupe', data={'test': True})
        first = self.env['unifaun.webhook.event']._process_payload(
            self.config, payload)
        self.assertTrue(first)
        second = self.env['unifaun.webhook.event']._process_payload(
            self.config, payload)
        self.assertFalse(second)
        count = self.env['unifaun.webhook.event'].search_count(
            [('event_id', '=', 'evt_dupe')])
        self.assertEqual(count, 1)

    def test_missing_event_id_gets_a_generated_one(self):
        event = self.env['unifaun.webhook.event']._process_payload(
            self.config, {'subject': 'ORDER_CREATED', 'data': {}})
        self.assertTrue(event.event_id)
        self.assertTrue(event.event_id.startswith('test-'))

    # -- tracking ---------------------------------------------------------
    def test_tracking_falls_back_to_parcel_no(self):
        data = {'orderNo': 'X', 'shipmentNo': None,
                'parcels': [{'parcelNo': '111'}, {'parcelNo': '222'}]}
        self.assertEqual(
            self.env['unifaun.webhook.event']._tracking_from_data(data),
            '111, 222')

    def test_tracking_prefers_shipment_no(self):
        data = {'shipmentNo': '999', 'parcels': [{'parcelNo': '111'}]}
        self.assertEqual(
            self.env['unifaun.webhook.event']._tracking_from_data(data), '999')

    # -- last_event_at ----------------------------------------------------
    def test_last_event_at_is_updated(self):
        self.config.invalidate_recordset(['last_event_at'])
        self.env['unifaun.webhook.event']._process_payload(
            self.config, self._payload('evt_touch', data={'test': True}))
        self.config.invalidate_recordset(['last_event_at'])
        self.assertTrue(self.config.last_event_at)

    # -- endpoint url -----------------------------------------------------
    def test_endpoint_url_contains_company_and_token(self):
        url = self.config._get_endpoint_url()
        self.assertIn('/unifaun/webhook/%s/%s' % (
            self.company.id, self.config.token), url)

    # -- subject normalisation ---------------------------------------------
    def test_camel_case_subject_is_normalised(self):
        """The payload says 'ShipmentCreated'; the enum is SHIPMENT_CREATED."""
        Event = self.env['unifaun.webhook.event']
        self.assertEqual(
            Event._normalize_subject('ShipmentCreated'), 'SHIPMENT_CREATED')
        self.assertEqual(
            Event._normalize_subject('SHIPMENT_CREATED'), 'SHIPMENT_CREATED')
        self.assertEqual(
            Event._normalize_subject('OrderCreated'), 'ORDER_CREATED')
        self.assertEqual(
            Event._normalize_subject('OrderDeleted'), 'ORDER_DELETED')
        self.assertEqual(Event._normalize_subject(''), '')
        self.assertEqual(Event._normalize_subject(None), '')

    def test_payload_subject_from_live_probe_is_recognised(self):
        """Exact shape of the live Unifaun test event must not be 'unknown'."""
        event = self.env['unifaun.webhook.event']._process_payload(
            self.config, self._payload(
                'evt_camel', subject='ShipmentCreated', data={'test': True}))
        self.assertEqual(event.subject, 'SHIPMENT_CREATED')
        self.assertEqual(event.status, 'test')

    def test_live_payload_with_tracking_is_processed(self):
        event = self.env['unifaun.webhook.event']._process_payload(
            self.config, self._payload(
                'evt_camel_track', subject='ShipmentCreated',
                data={'orderNo': 'NO/SUCH/PICKING', 'shipmentNo': 'SMOKE123'}))
        self.assertEqual(event.subject, 'SHIPMENT_CREATED')
        self.assertEqual(event.status, 'unmatched')
