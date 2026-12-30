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
"""Guards for the payload errors the Unifaun API reported on a hand-made order.

What actually happened (order 26, 2026-12-29): a Unifaun order was created by
hand with no name, no packages and both parties set to an address-less
contact. The API answered ``status: INVALID`` with 13 error rows and created
a dead stored shipment. Three things were fixed and are locked here:

1. An empty ``name`` was sent as the literal string ``'false'`` (``orderNo``
   and ``reference``).
2. Incomplete addresses reached the API instead of failing locally.
3. An order with no parcels was sent at all.
"""
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase

from odoo.addons.delivery_unifaun_base.models.delivery import (
    unifaun_check_party_address, unifaun_clean_reference, unifaun_check_parcels)


class TestUnifaunPartyValidation(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.complete = cls.env['res.partner'].create({
            'name': 'Complete Party',
            'street': 'Gatan 1',
            'zip': '11359',
            'city': 'Stockholm',
            'country_id': cls.env.ref('base.se').id,
        })
        cls.empty = cls.env['res.partner'].create({'name': 'No Address'})

    # -- references -------------------------------------------------------
    def test_false_is_never_sent_as_reference(self):
        self.assertEqual(unifaun_clean_reference(False), '')
        self.assertEqual(unifaun_clean_reference(None), '')
        self.assertEqual(unifaun_clean_reference(''), '')
        self.assertEqual(unifaun_clean_reference('false'), '')
        self.assertEqual(unifaun_clean_reference('False'), '')
        self.assertEqual(unifaun_clean_reference('none'), '')
        # a real reference passes through
        self.assertEqual(
            unifaun_clean_reference('WH/OUT/00038'), 'WH/OUT/00038')

    def test_order_name_defaults_to_a_sequence(self):
        order = self.env['unifaun.order'].create({
            'partner_id': self.complete.id,
            'sender_partner_id': self.complete.id,
            'carrier_id': self.env['delivery.carrier'].create({
                'name': 'Seq Carrier', 'is_unifaun': True,
                'delivery_type': 'fixed',
                'product_id': self.env['product.product'].create({
                    'name': 'Seq Delivery', 'type': 'service'}).id,
            }).id,
        })
        self.assertTrue(order.name)
        self.assertNotIn(order.name.lower(), ('false', 'none'))

    # -- addresses --------------------------------------------------------
    def test_complete_address_passes(self):
        unifaun_check_party_address(self.complete, 'Sender')

    def test_empty_address_raises_readable_error(self):
        with self.assertRaises(UserError) as ctx:
            unifaun_check_party_address(self.empty, 'Sender')
        message = str(ctx.exception)
        self.assertIn('Sender', message)
        for field_name in ('street', 'zip', 'city', 'country'):
            self.assertIn(field_name, message)

    def test_only_zip_missing_is_reported(self):
        partner = self.env['res.partner'].create({
            'name': 'No Zip', 'street': 'Gatan 2', 'city': 'Stockholm',
            'country_id': self.env.ref('base.se').id,
        })
        with self.assertRaises(UserError) as ctx:
            unifaun_check_party_address(partner, 'Recipient')
        message = str(ctx.exception)
        self.assertIn('zip is missing', message)
        self.assertNotIn('street is missing', message)
        self.assertNotIn('city is missing', message)

    # -- parcels ----------------------------------------------------------
    def test_no_parcels_raises(self):
        with self.assertRaises(UserError):
            unifaun_check_parcels([])

    def test_parcels_present_passes(self):
        unifaun_check_parcels([{'copies': 1, 'weight': 2.0}])

    # -- payload: the fix in context ---------------------------------------
    def test_stored_shipment_refuses_incomplete_address(self):
        carrier = self.env['delivery.carrier'].create({
            'name': 'Validation Carrier', 'is_unifaun': True,
            'delivery_type': 'fixed', 'unifaun_service_code': 'P52',
            'unifaun_sender': 'PLAB', 'unifaun_customer_no': '20913457',
            'product_id': self.env['product.product'].create({
                'name': 'Validation Delivery', 'type': 'service'}).id,
        })
        order = self.env['unifaun.order'].create({
            'partner_id': self.empty.id,
            'sender_partner_id': self.empty.id,
            'carrier_id': carrier.id,
        })
        with self.assertRaises(UserError):
            order.order_stored_shipment()

    def test_missing_service_code_raises(self):
        carrier = self.env['delivery.carrier'].create({
            'name': 'No Service Code Carrier', 'is_unifaun': True,
            'delivery_type': 'fixed',
            'product_id': self.env['product.product'].create({
                'name': 'No Service Code Delivery',
                'type': 'service'}).id,
        })
        order = self.env['unifaun.order'].create({
            'partner_id': self.complete.id,
            'sender_partner_id': self.complete.id,
            'carrier_id': carrier.id,
        })
        # a package must exist so the parcel check passes first
        pkg = self.env['unifaun.package'].create({
            'unifaun_id': order.id,
            'weight_spec': 2.0,
            'copies': 1,
        })
        with self.assertRaises(UserError) as ctx:
            order.order_stored_shipment()
        self.assertIn('service code', str(ctx.exception))


class TestUnifaunInvalidResponse(TransactionCase):
    """The API's ``status: INVALID`` used to be swallowed.

    ``POST /stored-shipments`` answers HTTP 201 with ``status: INVALID`` and a
    list of error rows. The dead stored shipment was stored and the admin had
    to read the raw JSON. Now the booking raises a readable error naming the
    actual problem (missing agreement, missing license, wrong destination).
    """

    def test_license_error_names_the_license(self):
        from odoo.addons.delivery_unifaun_base.models.delivery import (
            unifaun_format_statuses)
        headline, rows = unifaun_format_statuses([
            {'type': 'error', 'messageCode': 'NoLicenseForService',
             'message': 'License for service is missing.'},
        ])
        self.assertIn('no license for this service', headline)
        self.assertEqual(len(rows), 1)
        self.assertIn('NoLicenseForService', rows[0])
        self.assertIn('Unifaun/nShift support', rows[0])

    def test_custno_error_names_the_agreement(self):
        from odoo.addons.delivery_unifaun_base.models.delivery import (
            unifaun_format_statuses)
        headline, rows = unifaun_format_statuses([
            {'type': 'error', 'messageCode': 'CustNoNotMandatory',
             'message': 'The user has no customer number for this carrier.'},
        ])
        self.assertIn('customer number', headline)
        self.assertIn('CustNoNotMandatory', rows[0])

    def test_account_error_is_preferred_as_headline(self):
        """A licence problem explains the other rows, so it leads."""
        from odoo.addons.delivery_unifaun_base.models.delivery import (
            unifaun_format_statuses)
        headline, rows = unifaun_format_statuses([
            {'type': 'error', 'messageCode': 'NoRoute',
             'message': 'Service unavailable to the selected destination.'},
            {'type': 'error', 'messageCode': 'NoLicenseForService',
             'message': 'License for service is missing.'},
        ])
        self.assertIn('no license', headline)
        self.assertEqual(len(rows), 2)
        self.assertIn('NoRoute', rows[0])
        self.assertIn('NoLicenseForService', rows[1])

    def test_unknown_code_still_produces_a_row(self):
        from odoo.addons.delivery_unifaun_base.models.delivery import (
            unifaun_format_statuses)
        headline, rows = unifaun_format_statuses([
            {'type': 'error', 'messageCode': 'SomethingNew',
             'message': 'Unexpected.', 'field': 'Party_Zip'},
        ])
        self.assertEqual(headline, 'Unifaun rejected the booking.')
        self.assertIn('SomethingNew (Party_Zip)', rows[0])

    def test_no_errors_returns_empty(self):
        from odoo.addons.delivery_unifaun_base.models.delivery import (
            unifaun_format_statuses)
        self.assertEqual(unifaun_format_statuses([]), ('', []))
        self.assertEqual(unifaun_format_statuses(
            [{'type': 'info', 'messageCode': 'X'}]), ('', []))

    def test_invalid_response_raises_and_stores_nothing(self):
        from odoo.addons.delivery_unifaun_base.models.delivery import (
            unifaun_raise_on_invalid)
        with self.assertRaises(UserError) as ctx:
            unifaun_raise_on_invalid(
                {'status': 'INVALID', 'id': 123,
                 'statuses': [{'type': 'error',
                               'messageCode': 'CustNoNotMandatory',
                               'message': 'no cust'}]},
                'Postnord - Brev')
        message = str(ctx.exception)
        self.assertIn('could not book', message)
        self.assertIn('Postnord - Brev', message)
        self.assertIn('customer number', message)

    def test_ready_response_does_not_raise(self):
        from odoo.addons.delivery_unifaun_base.models.delivery import (
            unifaun_raise_on_invalid)
        # must not raise
        unifaun_raise_on_invalid({'status': 'READY', 'id': 1})
        unifaun_raise_on_invalid({'status_code': 400, 'text': 'nope'})
        unifaun_raise_on_invalid(None)


class TestUnifaunTestMode(TransactionCase):
    """Test mode redirects booking notifications away from real recipients.

    A booking against the live account creates a real shipment and several
    services send a real SMS/e-mail to the recipient at that point. Test mode
    replaces the recipient's contact details with the test recipient so a
    made-up or copied phone number can never reach a real person.
    """

    def _apply(self, values):
        from odoo.addons.delivery_unifaun_base.models.delivery import (
            unifaun_apply_test_mode)
        return unifaun_apply_test_mode(values, self.env)

    def setUp(self):
        super().setUp()
        self.icp = self.env['ir.config_parameter'].sudo()

    def test_off_by_default(self):
        self.icp.set_param('unifaun.test_mode', '0')
        values = {'phone': '0701234567', 'mobile': '0701234567',
                  'email': 'kund@example.se'}
        self.assertEqual(self._apply(dict(values)), values,
                         'test mode off must leave the payload untouched')

    def test_phone_and_email_are_replaced(self):
        self.icp.set_param('unifaun.test_mode', '1')
        self.icp.set_param('unifaun.test_phone', '+46725020525')
        self.icp.set_param('unifaun.test_email', 'marcus.karlsson@vertel.se')
        out = self._apply({'phone': '0701234567', 'mobile': '0701234567',
                           'sms': '0701234567', 'email': 'kund@example.se'})
        self.assertEqual(out['phone'], '+46725020525')
        self.assertEqual(out['mobile'], '+46725020525')
        self.assertEqual(out['sms'], '+46725020525')
        self.assertEqual(out['email'], 'marcus.karlsson@vertel.se')

    def test_empty_recipient_still_gets_the_test_contact(self):
        """A recipient with no phone at all must not become reachable."""
        self.icp.set_param('unifaun.test_mode', '1')
        self.icp.set_param('unifaun.test_phone', '+46725020525')
        self.icp.set_param('unifaun.test_email', 'marcus.karlsson@vertel.se')
        out = self._apply({'phone': '', 'mobile': '', 'email': ''})
        self.assertEqual(out['phone'], '+46725020525')
        self.assertEqual(out['email'], 'marcus.karlsson@vertel.se')

    def test_blank_test_contact_leaves_the_value_alone(self):
        self.icp.set_param('unifaun.test_mode', '1')
        self.icp.set_param('unifaun.test_phone', '')
        self.icp.set_param('unifaun.test_email', 'marcus.karlsson@vertel.se')
        out = self._apply({'phone': '0701234567', 'email': 'kund@example.se'})
        self.assertEqual(out['phone'], '0701234567')
        self.assertEqual(out['email'], 'marcus.karlsson@vertel.se')

    def test_name_and_address_are_untouched(self):
        self.icp.set_param('unifaun.test_mode', '1')
        self.icp.set_param('unifaun.test_phone', '+46725020525')
        out = self._apply({'name': 'Kund AB', 'address1': 'Gatan 1',
                           'zipcode': '11359', 'phone': '0701234567'})
        self.assertEqual(out['name'], 'Kund AB')
        self.assertEqual(out['address1'], 'Gatan 1')
        self.assertEqual(out['zipcode'], '11359')

    def test_receiver_record_uses_the_test_contact(self):
        self.icp.set_param('unifaun.test_mode', '1')
        self.icp.set_param('unifaun.test_phone', '+46725020525')
        self.icp.set_param('unifaun.test_email', 'marcus.karlsson@vertel.se')
        partner = self.env['res.partner'].create({
            'name': 'Has Real Phone', 'street': 'Gatan 2', 'zip': '11359',
            'city': 'Stockholm', 'country_id': self.env.ref('base.se').id,
            'phone': '0701234567', 'email': 'kund@example.se'})
        picking = self.env['stock.picking'].new({'partner_id': partner.id})
        rec = picking.unifaun_receiver_record(partner)
        self.assertEqual(rec['phone'], '+46725020525')
        self.assertEqual(rec['email'], 'marcus.karlsson@vertel.se')
