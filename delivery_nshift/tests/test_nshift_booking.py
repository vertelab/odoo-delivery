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
"""Tests for nShift booking, documents and cancellation (tasks 6.1–6.6).

EVERY nShift call is mocked (rule 3): ``nshift.api._nshift_send()`` — the one
transport seam — is replaced by a recorder that answers from a list of canned
responses, the same pattern the configuration tests use.
"""

from datetime import datetime, timedelta

from odoo.exceptions import UserError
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

    def __init__(self, status_code=200, payload=None, headers=None, content=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = '' if payload is None else str(payload)
        if content is not None:
            self.content = content
        else:
            self.content = b'' if payload is None else b'1'

    def json(self):
        if self._payload is None:
            raise ValueError('no JSON in this response')
        return self._payload


class NshiftSendRecorder:
    """Stand-in for ``nshift.api._nshift_send()`` — same pattern as the config tests."""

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


class NshiftBookingCase(TransactionCase):
    """Booking lifecycle, double-booking guard, 502/504, documents, void."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.country_se = cls.env.ref('base.se')
        cls.warehouse = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.env.company.id)], limit=1)
        cls.picking_type = cls.warehouse.out_type_id
        cls.carrier = cls.env['delivery.carrier'].create({
            'name': 'nShift PostNord Home',
            'delivery_type': 'base_on_rule',
            'product_id': cls.env['product.product'].create({
                'name': 'nShift Delivery Product',
                'type': 'service',
            }).id,
            'is_nshift': True,
            'nshift_carrier_definition_id': 'POSTNORD_SE',
            'nshift_service_definition_id': 'POSTNORD_HOME',
        })

    def setUp(self):
        super().setUp()
        self.api = self.env['nshift.api']
        self.config = self.env['ir.config_parameter'].sudo()
        self.config.set_param(PARAM_ACCOUNT_ID, 'acc-123')
        self.config.set_param(PARAM_SHIPMENT_CHANNEL_ID, 'chan-456')
        self.config.set_param(PARAM_ENVIRONMENT, 'STAGING')
        self.patch(type(self.api), '_get_nshift_secret',
                   lambda *a, **kw: (FAKE_CLIENT_ID, FAKE_CLIENT_SECRET))
        self.api._nshift_clear_token()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _patch_send(self, responses):
        recorder = NshiftSendRecorder(responses)
        self.patch(type(self.api), '_nshift_send', recorder)
        return recorder

    def _book_expecting_user_error(self, picking):
        """Call book_picking() expecting UserError, WITHOUT a savepoint.

        Odoo 18's ``assertRaises`` wraps the call in a savepoint that is
        rolled back when the exception is raised (odoo/tests/common.py
        ``_assertRaises``). That would throw away the ``nshift.transport``
        row book_picking() writes *before* the API call — the very row the
        502/504/400 tests must inspect. A plain try/except keeps the writes.
        """
        try:
            self.env['nshift.booking'].book_picking(picking)
        except UserError as exc:
            return exc
        self.fail('book_picking() did not raise UserError')

    def _company_partner(self):
        partner = self.env.company.partner_id
        partner.write({
            'street': 'Storgatan 1', 'city': 'Stockholm',
            'zip': '111 22', 'country_id': self.country_se.id,
        })
        return partner

    def _customer(self):
        return self.env['res.partner'].create({
            'name': 'Test Customer',
            'street': 'Kungsgatan 5',
            'city': 'Göteborg',
            'zip': '411 15',
            'country_id': self.country_se.id,
        })

    def _picking(self, state='assigned', carrier=None):
        """A picking with a move on a stock product, in the asked state."""
        self._company_partner()
        product = self.env['product.product'].create({
            'name': 'Booked Product',
            'type': 'consu',
            'is_storable': True,
            'weight': 1.5,
        })
        move = self.env['stock.move'].create({
            'name': product.name,
            'product_id': product.id,
            'product_uom_qty': 1,
            'product_uom': product.uom_id.id,
            'location_id': self.warehouse.lot_stock_id.id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
        })
        picking = self.env['stock.picking'].create({
            'picking_type_id': self.picking_type.id,
            'location_id': self.warehouse.lot_stock_id.id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
            'partner_id': self._customer().id,
            'carrier_id': (carrier or self.carrier).id,
            'move_ids': [(6, 0, move.ids)],
        })
        if state == 'assigned':
            picking.write({'state': 'assigned'})
        return picking

    def _booking_answer(self, **kwargs):
        values = {
            'id': 'booking-1',
            'serial': '6250197719',
            'state': 'BOOKED',
            'tracker': {'id': 'tracker-1', 'status': 'BOOKED'},
            'documents': [],
        }
        values.update(kwargs)
        return values

    # ------------------------------------------------------------------
    # 6.1 Models
    # ------------------------------------------------------------------
    def test_models_exist(self):
        """nshift.transport and nshift.document exist as models."""
        self.assertIn('nshift.transport', self.env)
        self.assertIn('nshift.document', self.env)

    def test_transport_lifecycle_fields(self):
        """A transport has the lifecycle states and the tracking fields."""
        Transport = self.env['nshift.transport']
        states = dict(Transport._fields['state'].selection)
        for key in ('draft', 'unclear', 'booked', 'error', 'voided'):
            self.assertIn(key, states)
        for field in ('shipment_booking_id', 'serial', 'tracker_id',
                      'tracker_status', 'tracking_link', 'document_ids'):
            self.assertIn(field, Transport._fields)
        tracker_states = dict(Transport._fields['tracker_status'].selection)
        for key in ('BOOKED', 'DISPATCHED', 'DELIVERED', 'VOID'):
            self.assertIn(key, tracker_states)

    def test_transport_default_state_is_draft(self):
        transport = self.env['nshift.transport'].create({'name': 'T-1'})
        self.assertEqual(transport.state, 'draft')

    def test_document_records_type_and_format(self):
        """A document records its type, format and attachment."""
        transport = self.env['nshift.transport'].create({'name': 'T-2'})
        attachment = self.env['ir.attachment'].create({
            'name': 'label.pdf', 'type': 'binary', 'datas': b'dGVzdA==',
        })
        document = self.env['nshift.document'].create({
            'transport_id': transport.id,
            'document_id': 'doc-1',
            'document_type': 'LABEL',
            'content_type': 'pdf',
            'media_type': 'laser-a4',
            'pages': 1,
            'attachment_id': attachment.id,
            'filename': 'label.pdf',
        })
        self.assertEqual(document.document_type, 'LABEL')
        self.assertEqual(document.content_type, 'pdf')
        self.assertEqual(document.attachment_id, attachment)

    # ------------------------------------------------------------------
    # 6.2 Picking link and booking button
    # ------------------------------------------------------------------
    def test_picking_links_to_transport(self):
        """A picking has nshift_transport_id and is ready to book when assigned."""
        picking = self._picking(state='assigned')
        self.assertTrue(picking.nshift_is_ready_to_book)
        transport = self.env['nshift.transport'].create({
            'name': picking.name, 'picking_id': picking.id,
        })
        picking.nshift_transport_id = transport
        self.assertEqual(picking.nshift_transport_id, transport)
        self.assertEqual(transport.picking_ids, picking)

    def test_not_ready_picking_is_not_bookable(self):
        """A draft picking is not ready to book."""
        picking = self._picking(state='draft')
        self.assertFalse(picking.nshift_is_ready_to_book)

    def test_picking_view_has_booking_button(self):
        """The picking form shows the booking button, guarded by readiness."""
        view = self.env.ref('delivery_nshift.view_picking_form_nshift')
        arch = view._get_combined_arch()
        buttons = {node.get('name'): node for node in arch.iter('button')}
        self.assertIn('action_nshift_book', buttons)
        self.assertEqual(
            buttons['action_nshift_book'].get('invisible'),
            'not nshift_is_ready_to_book')

    # ------------------------------------------------------------------
    # 6.3 Booking via inline endpoint
    # ------------------------------------------------------------------
    def test_booking_posts_inline_and_stores_answer(self):
        """book_picking() POSTs the inline payload and saves the answer."""
        picking = self._picking(state='assigned')
        recorder = self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(200, self._booking_answer()),
        ])
        transport = self.env['nshift.booking'].book_picking(picking)
        self.assertEqual(transport.state, 'booked')
        self.assertEqual(transport.shipment_booking_id, 'booking-1')
        self.assertEqual(transport.serial, '6250197719')
        self.assertEqual(transport.tracker_id, 'tracker-1')
        self.assertEqual(transport.tracker_status, 'BOOKED')
        self.assertEqual(picking.nshift_transport_id, transport)
        # The booking call is a POST to the inline endpoint.
        booking_call = [c for c in recorder.calls
                        if c['url'].endswith('/v1/shipment-bookings/inline')]
        self.assertEqual(len(booking_call), 1)
        self.assertEqual(booking_call[0]['method'], 'POST')
        payload = booking_call[0]['json']
        self.assertEqual(payload['shipmentChannelId'], 'chan-456')
        self.assertEqual(payload['carrierDefinitionId'], 'POSTNORD_SE')
        self.assertEqual(payload['serviceDefinitionId'], 'POSTNORD_HOME')
        self.assertEqual(len(payload['parties']), 2)
        self.assertEqual(
            sorted(p['roles'][0] for p in payload['parties']),
            ['RECEIVER', 'SENDER'])
        self.assertEqual(len(payload['parcels']), 1)

    def test_booking_requires_ready_picking(self):
        """A draft picking cannot be booked."""
        picking = self._picking(state='draft')
        self._patch_send([FakeResponse(200, {'accessToken': 'tok-1',
                                              'expiresAt': _future_ms()})])
        with self.assertRaises(UserError):
            self.env['nshift.booking'].book_picking(picking)

    def test_booking_requires_nshift_carrier(self):
        """A picking with a non-nShift carrier cannot be booked."""
        picking = self._picking(state='assigned')
        picking.carrier_id = self.env['delivery.carrier'].create({
            'name': 'Plain carrier',
            'delivery_type': 'fixed',
            'product_id': self.env['product.product'].create({
                'name': 'Plain product', 'type': 'service'}).id,
        })
        with self.assertRaises(UserError):
            self.env['nshift.booking'].book_picking(picking)

    # ------------------------------------------------------------------
    # 6.4 Double booking and 502/504
    # ------------------------------------------------------------------
    def test_double_booking_is_prevented(self):
        """A second booking on an already-booked picking is refused."""
        picking = self._picking(state='assigned')
        self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(200, self._booking_answer()),
        ])
        self.env['nshift.booking'].book_picking(picking)
        with self.assertRaises(UserError):
            self.env['nshift.booking'].book_picking(picking)

    def test_504_marks_booking_unclear_without_retry(self):
        """A 504 leaves the transport 'unclear' and makes exactly one call."""
        picking = self._picking(state='assigned')
        recorder = self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(504, {'message': 'gateway timeout'}),
        ])
        self._book_expecting_user_error(picking)
        transport = self.env['nshift.transport'].search(
            [('picking_id', '=', picking.id)], limit=1)
        self.assertTrue(transport)
        self.assertEqual(transport.state, 'unclear')
        self.assertIn('504', transport.last_status_message)
        inline_calls = [c for c in recorder.calls
                        if c['url'].endswith('/v1/shipment-bookings/inline')]
        self.assertEqual(len(inline_calls), 1, "no automatic retry on 502/504")
        # An unclear booking also blocks a second attempt.
        with self.assertRaises(UserError):
            self.env['nshift.booking'].book_picking(picking)

    def test_502_marks_booking_unclear(self):
        """A 502 is unclear too."""
        picking = self._picking(state='assigned')
        self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(502, {'message': 'bad gateway'}),
        ])
        self._book_expecting_user_error(picking)
        transport = self.env['nshift.transport'].search(
            [('picking_id', '=', picking.id)], limit=1)
        self.assertEqual(transport.state, 'unclear')

    def test_400_marks_booking_error(self):
        """A 400 leaves the booking in 'error' with nShift's message."""
        picking = self._picking(state='assigned')
        self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(400, {'message': 'bad request'}),
        ])
        self._book_expecting_user_error(picking)
        transport = self.env['nshift.transport'].search(
            [('picking_id', '=', picking.id)], limit=1)
        self.assertEqual(transport.state, 'error')
        self.assertIn('400', transport.last_status_message)

    # ------------------------------------------------------------------
    # 6.5 Documents
    # ------------------------------------------------------------------
    def test_documents_are_fetched_and_stored_as_attachments(self):
        """fetch_documents() generates, downloads and stores the documents."""
        transport = self.env['nshift.transport'].create({
            'name': 'DOC-1', 'state': 'booked',
            'shipment_booking_id': 'booking-1',
            'tracker_id': 'tracker-1', 'serial': '6250197719',
        })
        self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(200, {'documents': [{
                'id': 'doc-1', 'documentType': 'LABEL',
                'contentType': 'pdf', 'mediaType': 'laser-a4', 'pages': 1,
            }]}),
            FakeResponse(200, content=b'%PDF-1.4 test'),
        ])
        self.env['nshift.booking'].fetch_documents(transport)
        self.assertEqual(len(transport.document_ids), 1)
        document = transport.document_ids
        self.assertEqual(document.document_type, 'LABEL')
        self.assertEqual(document.content_type, 'pdf')
        self.assertEqual(document.media_type, 'laser-a4')
        self.assertEqual(document.document_id, 'doc-1')
        self.assertTrue(document.attachment_id)
        self.assertEqual(document.attachment_id.mimetype, 'application/pdf')
        # ``datas`` reads back base64; compare the decoded raw bytes.
        self.assertEqual(document.attachment_id.raw, b'%PDF-1.4 test')
        self.assertEqual(document.attachment_id.res_model, 'nshift.transport')
        self.assertEqual(document.attachment_id.res_id, transport.id)

    def test_multiple_documents_are_all_stored(self):
        """Every document in the list is stored and listed."""
        transport = self.env['nshift.transport'].create({
            'name': 'DOC-2', 'state': 'booked',
            'shipment_booking_id': 'booking-2', 'tracker_id': 'tracker-2',
        })
        self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(200, {'documents': [
                {'id': 'doc-1', 'documentType': 'LABEL', 'contentType': 'pdf'},
                {'id': 'doc-2', 'documentType': 'DOCUMENT', 'contentType': 'pdf'},
            ]}),
            FakeResponse(200, content=b'label'),
            FakeResponse(200, content=b'document'),
        ])
        self.env['nshift.booking'].fetch_documents(transport)
        self.assertEqual(len(transport.document_ids), 2)
        self.assertEqual(
            sorted(transport.document_ids.mapped('document_type')),
            ['DOCUMENT', 'LABEL'])

    # ------------------------------------------------------------------
    # 6.6 Void
    # ------------------------------------------------------------------
    def test_void_tracker_sets_voided(self):
        """void_transport() DELETEs the tracker and marks the booking voided."""
        transport = self.env['nshift.transport'].create({
            'name': 'VOID-1', 'state': 'booked',
            'shipment_booking_id': 'booking-1', 'tracker_id': 'tracker-1',
            'tracker_status': 'BOOKED', 'serial': '6250197719',
        })
        recorder = self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(204),
        ])
        result = self.env['nshift.booking'].void_transport(transport)
        self.assertTrue(result['ok'])
        self.assertEqual(transport.state, 'voided')
        self.assertEqual(transport.tracker_status, 'VOID')
        delete_call = [c for c in recorder.calls if c['method'] == 'DELETE']
        self.assertEqual(len(delete_call), 1)
        self.assertTrue(delete_call[0]['url'].endswith('/v1/trackers/tracker-1'))

    def test_void_already_voided_reports_a_message(self):
        """Voiding a voided booking says so instead of failing."""
        transport = self.env['nshift.transport'].create({
            'name': 'VOID-2', 'state': 'voided', 'tracker_status': 'VOID',
            'tracker_id': 'tracker-2',
        })
        self._patch_send([FakeResponse(200, {'accessToken': 'tok-1',
                                              'expiresAt': _future_ms()})])
        result = self.env['nshift.booking'].void_transport(transport)
        self.assertFalse(result['ok'])
        self.assertIn('already voided', result['message'])

    def test_void_409_from_nshift_reports_already_voided(self):
        """A 409 from nShift is reported as already voided, not a traceback."""
        transport = self.env['nshift.transport'].create({
            'name': 'VOID-3', 'state': 'booked', 'tracker_id': 'tracker-3',
            'shipment_booking_id': 'booking-3', 'tracker_status': 'BOOKED',
        })
        self._patch_send([
            FakeResponse(200, {'accessToken': 'tok-1', 'expiresAt': _future_ms()}),
            FakeResponse(409, {'message': 'already voided'}),
        ])
        result = self.env['nshift.booking'].void_transport(transport)
        self.assertFalse(result['ok'])
        self.assertIn('already voided', result['message'])
        self.assertEqual(transport.state, 'voided')
        self.assertEqual(transport.tracker_status, 'VOID')
