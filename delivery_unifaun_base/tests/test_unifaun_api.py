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
"""Tests for the Unifaun HTTP seam (connection test, order, label).

EVERY outbound request is mocked: ``delivery_unifaun_base.models.delivery``
gets its ``requests`` replaced by a recorder. Odoo's test framework raises
``BlockedRequest`` on a real outbound request and retries forever, so an
unmocked test would hang rather than fail.
"""

from odoo.tests.common import TransactionCase

from odoo.addons.delivery_unifaun_base.models import delivery as delivery_module


class FakeResponse:
    """The ``requests.Response`` surface the Unifaun client actually uses."""

    def __init__(self, status_code=200, payload=None, content=b'PDF'):
        self.status_code = status_code
        self._payload = payload
        self.text = '' if payload is None else str(payload)
        self.content = content

    def json(self):
        if self._payload is None:
            raise ValueError('no JSON in this response')
        return self._payload


class RequestsRecorder:
    """Stand-in for the module's ``requests`` object."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def _record(self, method, url, **kwargs):
        self.calls.append({'method': method, 'url': url, 'kwargs': kwargs})
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0] if self.responses else FakeResponse(200, {})

    def get(self, url, **kwargs):
        return self._record('get', url, **kwargs)

    def post(self, url, **kwargs):
        return self._record('post', url, **kwargs)

    def delete(self, url, **kwargs):
        return self._record('delete', url, **kwargs)


class TestUnifaunConnectionTest(TransactionCase):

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
        cls.icp = cls.env['ir.config_parameter'].sudo()

    def setUp(self):
        super().setUp()
        self.icp.set_param('unifaun.url', 'https://api.unifaun.com/rs-extapi/v1')
        self.patch_secret('key', 'pass')

    def patch_secret(self, key, password):
        self.patch(type(self.carrier), '_get_unifaun_secret',
                   lambda self: (key, password))

    def patch_requests(self, responses):
        recorder = RequestsRecorder(responses)
        self.patch(delivery_module, 'requests', recorder)
        return recorder

    # ------------------------------------------------------------------
    # 4.1 happy path
    # ------------------------------------------------------------------
    def test_connection_ok(self):
        recorder = self.patch_requests([FakeResponse(200, {'content': []})])
        ok, message = self.carrier._unifaun_connection_test()
        self.assertTrue(ok, message)
        self.assertIn('200', message)
        # The connection test must hit an endpoint the API actually has.
        # /partners does not exist (404); /stored-shipments does.
        self.assertTrue(
            recorder.calls[0]['url'].endswith('/stored-shipments'),
            recorder.calls[0]['url'])

    # ------------------------------------------------------------------
    # 4.1 401
    # ------------------------------------------------------------------
    def test_connection_401(self):
        self.patch_requests([FakeResponse(401, {'error': 'Unauthorized'})])
        ok, message = self.carrier._unifaun_connection_test()
        self.assertFalse(ok)
        self.assertIn('401', message)

    # ------------------------------------------------------------------
    # 5.2 missing credential
    # ------------------------------------------------------------------
    def test_connection_missing_credential(self):
        self.patch_secret(False, False)
        ok, message = self.carrier._unifaun_connection_test()
        self.assertFalse(ok)
        self.assertIn('No Unifaun API-key', message)

    # ------------------------------------------------------------------
    # 5.2 empty unifaun.url
    # ------------------------------------------------------------------
    def test_connection_missing_url(self):
        self.icp.set_param('unifaun.url', '')
        ok, message = self.carrier._unifaun_connection_test()
        self.assertFalse(ok)
        self.assertIn('URL is not configured', message)

    # ------------------------------------------------------------------
    # 5.2 network error does not raise
    # ------------------------------------------------------------------
    def test_connection_network_error_is_reported(self):
        class Boom:
            def get(self, *a, **kw):
                raise ConnectionError('no route')
            def post(self, *a, **kw):
                raise ConnectionError('no route')
            def delete(self, *a, **kw):
                raise ConnectionError('no route')
        self.patch(delivery_module, 'requests', Boom())
        ok, message = self.carrier._unifaun_connection_test()
        self.assertFalse(ok)
        self.assertIn('Could not reach Unifaun', message)

    # ------------------------------------------------------------------
    # 4.1 the settings button returns a notification action
    # ------------------------------------------------------------------
    def test_settings_button_returns_notification(self):
        self.patch_requests([FakeResponse(200, {'content': []})])
        settings = self.env['res.config.settings'].create({})
        action = settings.unifaun_connection_test()
        self.assertEqual(action['type'], 'ir.actions.client')
        self.assertEqual(action['tag'], 'display_notification')
        self.assertEqual(action['params']['type'], 'success')


class TestUnifaunOrderAndLabel(TransactionCase):
    """4.2 create_unifaun_order + 4.3 label attachment (mocked HTTP)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.icp = cls.env['ir.config_parameter'].sudo()
        cls.product = cls.env['product.product'].create({
            'name': 'Unifaun Test Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.partner = cls.env['res.partner'].create({
            'name': 'Unifaun Test Customer',
            'street': 'Testgatan 1',
            'city': 'Stockholm',
            'zip': '11122',
            'country_id': cls.env.ref('base.se').id,
        })
        cls.carrier = cls.env['delivery.carrier'].create({
            'name': 'Unifaun Test Carrier',
            'is_unifaun': True,
            'delivery_type': 'fixed',
            'product_id': cls.env['product.product'].create({
                'name': 'Unifaun Test Delivery Product',
                'type': 'service',
            }).id,
        })

    def setUp(self):
        super().setUp()
        self.icp.set_param('unifaun.url', 'https://api.unifaun.com/rs-extapi/v1')
        self.patch(type(self.carrier), '_get_unifaun_secret',
                   lambda self: ('key', 'pass'))

    def _make_done_picking(self):
        pt = self.env.ref('stock.picking_type_out')
        location_stock = self.env.ref('stock.stock_location_stock')
        location_customers = self.env.ref('stock.stock_location_customers')
        picking = self.env['stock.picking'].create({
            'picking_type_id': pt.id,
            'partner_id': self.partner.id,
            'location_id': location_stock.id,
            'location_dest_id': location_customers.id,
            'carrier_id': self.carrier.id,
        })
        self.env['stock.move'].create({
            'product_id': self.product.id,
            'product_uom_qty': 1,
            'name': self.product.name,
            'location_id': location_stock.id,
            'location_dest_id': location_customers.id,
            'picking_id': picking.id,
        })
        picking.action_confirm()
        picking.move_ids.quantity = 1
        picking.move_ids.picked = True
        picking._action_done()
        return picking

    # ------------------------------------------------------------------
    # 4.2 create_unifaun_order creates a unifaun.order on the picking
    # ------------------------------------------------------------------
    def test_create_unifaun_order(self):
        picking = self._make_done_picking()
        self.assertEqual(picking.state, 'done')
        action = picking.create_unifaun_order()
        self.assertTrue(picking.unifaun_id, 'picking has no unifaun order')
        self.assertEqual(picking.unifaun_id.picking_ids, picking)
        self.assertEqual(action['res_model'], 'unifaun.order')

    # ------------------------------------------------------------------
    # 4.2 not done picking is refused
    # ------------------------------------------------------------------
    def test_create_unifaun_order_requires_done(self):
        pt = self.env.ref('stock.picking_type_out')
        picking = self.env['stock.picking'].create({
            'picking_type_id': pt.id,
            'partner_id': self.partner.id,
            'location_id': self.env.ref('stock.stock_location_stock').id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
            'carrier_id': self.carrier.id,
        })
        with self.assertRaises(Exception):
            picking.create_unifaun_order()

    # ------------------------------------------------------------------
    # 4.3 label download creates a pdf attachment
    # ------------------------------------------------------------------
    def test_label_download_creates_pdf_attachment(self):
        recorder = RequestsRecorder([
            FakeResponse(200, content=b'%PDF-1.4 fake label'),
        ])
        self.patch(delivery_module, 'requests', recorder)
        attachment = self.carrier.unifaun_download({
            'description': 'label',
            'href': 'https://api.unifaun.com/rs-extapi/v1/foo/bar.pdf',
        })
        self.assertEqual(attachment.mimetype, 'application/pdf')
        self.assertTrue(attachment.name.endswith('.pdf'))
        self.assertTrue(attachment.datas)
        self.assertEqual(recorder.calls[0]['method'], 'get')


class TestUnifaunNshiftExclusivity(TransactionCase):
    """4.4 the Unifaun and nShift Go blocks never show at the same time."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.carrier = cls.env['delivery.carrier'].create({
            'name': 'Unifaun Exclusivity Carrier',
            'is_unifaun': True,
            'delivery_type': 'fixed',
            'product_id': cls.env['product.product'].create({
                'name': 'Unifaun Exclusivity Product',
                'type': 'service',
            }).id,
        })

    def test_unifaun_block_is_gated_on_is_unifaun(self):
        """The Unifaun page is invisible unless is_unifaun is set."""
        from lxml import etree
        view = self.env.ref('delivery.view_delivery_carrier_form')
        arch = etree.tostring(view._get_combined_arch()).decode()
        self.assertIn('is_unifaun', arch)
        # The page carrying the Unifaun fields must be gated, not always shown.
        self.assertRegex(
            arch, r'<page[^>]*string="Unifaun"[^>]*invisible="is_unifaun == False"')

    def test_both_flags_rejected_when_nshift_is_installed(self):
        """is_unifaun + is_nshift is refused when delivery_nshift is present."""
        if 'is_nshift' not in self.env['delivery.carrier']._fields:
            self.skipTest('delivery_nshift is not installed')
        with self.assertRaises(Exception):
            self.carrier.write({'is_nshift': True})


class TestUnifaunStoredShipmentPayload(TransactionCase):
    """The stored-shipment payload must match the Unifaun API contract.

    Regression for the duplicate top-level ``contact`` key: two entries in the
    same dict meant the sender contact was always clobbered, and the value was
    a raw ``res.partner`` id (int) where the API expects an address-party
    string. The shipment object has no top-level ``contact`` field.
    """

    TOP_LEVEL_FIELDS = {
        'sender', 'receiver', 'service', 'parcels', 'orderNo',
        'senderReference', 'receiverReference', 'senderPartners', 'options',
        'returnPart', 'returnShipment',
    }

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.icp = cls.env['ir.config_parameter'].sudo()
        cls.product = cls.env['product.product'].create({
            'name': 'Unifaun Payload Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.partner = cls.env['res.partner'].create({
            'name': 'Payload Customer',
            'street': 'Payloadgatan 1',
            'city': 'Stockholm',
            'zip': '11122',
            'country_id': cls.env.ref('base.se').id,
        })
        cls.carrier = cls.env['delivery.carrier'].create({
            'name': 'Unifaun Payload Carrier',
            'is_unifaun': True,
            'delivery_type': 'fixed',
            # A carrier without a service code is rejected before the request
            # is built (order_stored_shipment validates it).
            'unifaun_service_code': 'P52',
            'unifaun_sender': 'PLAB',
            'unifaun_customer_no': '20913457',
            'product_id': cls.env['product.product'].create({
                'name': 'Payload Delivery Product',
                'type': 'service',
            }).id,
        })

    def setUp(self):
        super().setUp()
        self.icp.set_param('unifaun.url', 'https://api.unifaun.com/rs-extapi/v1')
        self.patch(type(self.carrier), '_get_unifaun_secret',
                   lambda self: ('key', 'pass'))

    def _make_done_picking(self):
        pt = self.env.ref('stock.picking_type_out')
        location_stock = self.env.ref('stock.stock_location_stock')
        location_customers = self.env.ref('stock.stock_location_customers')
        picking = self.env['stock.picking'].create({
            'picking_type_id': pt.id,
            'partner_id': self.partner.id,
            'location_id': location_stock.id,
            'location_dest_id': location_customers.id,
            'carrier_id': self.carrier.id,
        })
        self.env['stock.move'].create({
            'product_id': self.product.id,
            'product_uom_qty': 1,
            'name': self.product.name,
            'location_id': location_stock.id,
            'location_dest_id': location_customers.id,
            'picking_id': picking.id,
        })
        picking.action_confirm()
        picking.move_ids.quantity = 1
        picking.move_ids.picked = True
        picking._action_done()
        return picking

    def _capture_payload(self, picking):
        """Run order_stored_shipment() with a mock that keeps the JSON body."""
        recorder = RequestsRecorder([FakeResponse(201, {'id': '999'})])
        self.patch(delivery_module, 'requests', recorder)
        picking.order_stored_shipment()
        self.assertTrue(recorder.calls, 'order_stored_shipment made no request')
        call = recorder.calls[0]
        self.assertEqual(call['url'].rsplit('/', 1)[-1], 'stored-shipments')
        import json
        return json.loads(call['kwargs']['data'])

    def test_payload_has_no_top_level_contact(self):
        picking = self._make_done_picking()
        payload = self._capture_payload(picking)
        self.assertNotIn('contact', payload,
                         'top-level contact must not be sent')

    def test_payload_keys_match_api_contract(self):
        picking = self._make_done_picking()
        payload = self._capture_payload(picking)
        unknown = set(payload) - self.TOP_LEVEL_FIELDS
        self.assertFalse(unknown, 'unknown top-level keys: %s' % unknown)

    def test_payload_sends_no_raw_partner_id(self):
        picking = self._make_done_picking()
        payload = self._capture_payload(picking)
        def walk(node, path=''):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k == 'contact' and isinstance(v, int):
                        self.fail('raw int contact in payload at %s: %r' % (path + '/' + k, v))
                    walk(v, path + '/' + k)
            elif isinstance(node, list):
                for x in node:
                    walk(x)
        walk(payload)
        # The receiver party carries the contact name as a string.
        self.assertIsInstance(payload['receiver'].get('contact'), str)


class TestUnifaunConfirmStoredShipment(TransactionCase):
    """confirm_stored_shipment parses the shipment response.

    Regressions found in live testing against Unifaun (P52):
    * P52 leaves ``shipmentNo`` null and returns the traceable number on the
      parcel (``parcels[0].parcelNo``). Tracking must fall back to it.
    * ``mail.message`` has no ``type`` field in 18.0; the notification must be
      created with ``message_type``.
    * The related ``unifaun.order`` must receive shipmentid + tracking so the
      track & trace URL works for the order as well.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.icp = cls.env['ir.config_parameter'].sudo()
        cls.product = cls.env['product.product'].create({
            'name': 'Unifaun Confirm Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.partner = cls.env['res.partner'].create({
            'name': 'Unifaun Confirm Customer',
            'street': 'Confirmgatan 1',
            'city': 'Stockholm',
            'zip': '11122',
            'country_id': cls.env.ref('base.se').id,
        })
        cls.print_settings = cls.env['delivery.carrier.unifaun.print_settings'].create({
            'name': 'Test Print Settings',
            'format_1': 'laser-a4',
        })
        cls.carrier = cls.env['delivery.carrier'].create({
            'name': 'Unifaun Confirm Carrier',
            'is_unifaun': True,
            'unifaun_service_code': 'P52',
            'unifaun_sender': 'PLAB',
            'unifaun_customer_no': '20913457',
            'unifaun_print_settings_id': cls.print_settings.id,
            'delivery_type': 'fixed',
            'product_id': cls.env['product.product'].create({
                'name': 'Unifaun Confirm Delivery Product',
                'type': 'service',
            }).id,
        })

    def setUp(self):
        super().setUp()
        self.icp.set_param('unifaun.url', 'https://api.unifaun.com/rs-extapi/v1')
        self.patch(type(self.carrier), '_get_unifaun_secret',
                   lambda self: ('key', 'pass'))

    def _done_picking(self, stored_id='31963557'):
        pt = self.env.ref('stock.picking_type_out')
        location_stock = self.env.ref('stock.stock_location_stock')
        location_customers = self.env.ref('stock.stock_location_customers')
        picking = self.env['stock.picking'].create({
            'picking_type_id': pt.id,
            'partner_id': self.partner.id,
            'location_id': location_stock.id,
            'location_dest_id': location_customers.id,
            'carrier_id': self.carrier.id,
        })
        self.env['stock.move'].create({
            'product_id': self.product.id,
            'product_uom_qty': 1,
            'name': self.product.name,
            'location_id': location_stock.id,
            'location_dest_id': location_customers.id,
            'picking_id': picking.id,
        })
        picking.action_confirm()
        picking.move_ids.quantity = 1
        picking.move_ids.picked = True
        picking._action_done()
        picking.unifaun_stored_shipmentid = stored_id
        return picking

    def _confirm_response(self):
        """A real P52 confirm response: shipmentNo null, parcelNo present."""
        return [{
            'id': '34457461',
            'status': 'PRINTED',
            'shipmentNo': None,
            'orderNo': 'WH/OUT/00038',
            'serviceId': 'P52',
            'parcelCount': 1,
            'parcels': [{'parcelNo': '25567404081SE'}],
            'pdfs': [],
        }]

    @staticmethod
    def _parse_response(monkeypatch_result):
        return monkeypatch_result

    def test_tracking_falls_back_to_parcel_no(self):
        picking = self._done_picking()
        recorder = RequestsRecorder([FakeResponse(201, self._confirm_response())])
        self.patch(delivery_module, 'requests', recorder)
        picking.confirm_stored_shipment()
        self.assertEqual(picking.carrier_tracking_ref, '25567404081SE')
        self.assertEqual(picking.unifaun_shipmentid, '34457461')
        self.assertEqual(picking.number_of_packages, 1)

    def test_shipment_no_wins_when_present(self):
        picking = self._done_picking()
        resp = self._confirm_response()
        resp[0]['shipmentNo'] = 'SHIPNO123'
        recorder = RequestsRecorder([FakeResponse(201, resp)])
        self.patch(delivery_module, 'requests', recorder)
        picking.confirm_stored_shipment()
        self.assertEqual(picking.carrier_tracking_ref, 'SHIPNO123')

    def test_notification_uses_message_type(self):
        """mail.message has no `type` field in 18.0 (it is message_type)."""
        picking = self._done_picking()
        recorder = RequestsRecorder([FakeResponse(201, self._confirm_response())])
        self.patch(delivery_module, 'requests', recorder)
        picking.confirm_stored_shipment()
        msg = self.env['mail.message'].search([
            ('model', '=', 'stock.picking'),
            ('res_id', '=', picking.id),
            ('subject', '=', 'Shipment(s) Created'),
        ], limit=1)
        self.assertTrue(msg, 'no "Shipment(s) Created" message was created')
        self.assertEqual(msg.message_type, 'notification')

    def test_related_order_gets_shipmentid(self):
        picking = self._done_picking()
        order = self.env['unifaun.order'].create({
            'name': 'WH/OUT/TEST',
            'partner_id': self.partner.id,
            'sender_partner_id': self.env.company.partner_id.id,
            'carrier_id': self.carrier.id,
            'picking_ids': [(4, picking.id)],
        })
        picking.unifaun_id = order
        recorder = RequestsRecorder([FakeResponse(201, self._confirm_response())])
        self.patch(delivery_module, 'requests', recorder)
        picking.confirm_stored_shipment()
        self.assertEqual(order.shipmentid, '34457461')
        self.assertEqual(order.carrier_tracking_ref, '25567404081SE')


class TestUnifaunTrackAndTraceUrl(TransactionCase):
    """The track & trace URL builds with the carrier's secret and an 18.0 API.

    Regressions found in live testing:
    * ``urls.url_encode`` does not exist in werkzeug (it is ``urlencode``).
    * ``_get_unifaun_secret`` lives on delivery.carrier, not stock.picking.
    * unset templateId must not be rendered as the string "False".
    * picking must work off its own unifaun_shipmentid too (the order's
      shipmentid is not always set).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.icp = cls.env['ir.config_parameter'].sudo()
        cls.carrier = cls.env['delivery.carrier'].create({
            'name': 'Unifaun URL Carrier',
            'is_unifaun': True,
            'unifaun_service_code': 'P52',
            'unifaun_sender': 'PLAB',
            'unifaun_customer_no': '20913457',
            'delivery_type': 'fixed',
            'product_id': cls.env['product.product'].create({
                'name': 'Unifaun URL Delivery Product',
                'type': 'service',
            }).id,
        })

    def setUp(self):
        super().setUp()
        self.patch(type(self.carrier), '_get_unifaun_secret',
                   lambda self: ('KEY123', 'secret'))

    def test_url_built_from_picking_shipmentid(self):
        pt = self.env.ref('stock.picking_type_out')
        picking = self.env['stock.picking'].create({
            'picking_type_id': pt.id,
            'partner_id': self.env['res.partner'].create({'name': 'URL Customer'}).id,
            'location_id': self.env.ref('stock.stock_location_stock').id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
            'carrier_id': self.carrier.id,
        })
        picking.unifaun_shipmentid = '34457461'
        url = picking.unifaun_track_and_trace_url()
        self.assertIn('apiKey=KEY123', url)
        self.assertIn('unifaunonline.com', url)
        # An unset templateId must not show up as the literal "False".
        self.assertNotIn('False', url)

    def test_no_shipmentid_gives_empty_url(self):
        pt = self.env.ref('stock.picking_type_out')
        picking = self.env['stock.picking'].create({
            'picking_type_id': pt.id,
            'partner_id': self.env['res.partner'].create({'name': 'URL Customer 2'}).id,
            'location_id': self.env.ref('stock.stock_location_stock').id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
            'carrier_id': self.carrier.id,
        })
        self.assertEqual(picking.unifaun_track_and_trace_url(), '')


class TestUnifaunMailTemplates(TransactionCase):
    """The mail templates must use 18.0 rendering syntax.

    In 18.0 ``subject``/``email_from``/``email_to``/``lang`` are rendered by
    the ``inline_template`` engine (``{{ expr }}``), while ``body_html`` is a
    ``qweb`` field (``t-out``). The 14.0 ``${...}`` syntax left the lang field
    as the literal string ``${object.lang}`` -> "Invalid language code".
    """

    TEMPLATES = (
        'delivery_unifaun_base.unifaun_email_template',
        'delivery_unifaun_base.unifaun_order_email_template',
    )

    def test_char_fields_use_inline_template_syntax(self):
        for xmlid in self.TEMPLATES:
            tpl = self.env.ref(xmlid)
            for fname in ('subject', 'email_from', 'email_to', 'lang'):
                value = tpl[fname] or ''
                self.assertNotIn('${', value,
                                 '%s.%s still uses 14.0 syntax: %r' % (xmlid, fname, value))

    def test_body_uses_qweb_t_out(self):
        for xmlid in self.TEMPLATES:
            tpl = self.env.ref(xmlid)
            self.assertIn('t-out=', tpl.body_html or '',
                          '%s body_html is not qweb' % xmlid)

    def test_lang_renders_to_a_valid_language(self):
        """An unset/14.0 lang expression gave "Invalid language code"."""
        tpl = self.env.ref('delivery_unifaun_base.unifaun_email_template')
        partner = self.env['res.partner'].create({
            'name': 'Lang Test Customer',
            'lang': 'sv_SE',
        })
        pt = self.env.ref('stock.picking_type_out')
        picking = self.env['stock.picking'].create({
            'picking_type_id': pt.id,
            'partner_id': partner.id,
            'location_id': self.env.ref('stock.stock_location_stock').id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
        })
        lang = tpl._render_lang([picking.id])
        self.assertRegex(lang[picking.id], r'^[a-z]{2}_[A-Z]{2}$',
                         'lang did not render to a language code: %r' % lang[picking.id])
