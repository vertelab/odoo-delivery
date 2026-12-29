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
"""Signature verification for the Unifaun/nShift webhook.

The HMAC is

    HMAC-SHA256(key=signingSecret, msg=timestamp + "." + raw_body)

where the key is the full ``whsec_...`` string (including the prefix) and the
message is the **raw** request body. Verified live on 2026-12-29 against a real
Unifaun test event (``X-Nshift-Signature-256`` matched byte for byte).

The body below is the real body from that probe, but the secret is a synthetic
test value — a real signing secret must never be committed. The expected digest
is computed for the synthetic secret with an independent implementation, so the
test locks the formula (not the secret).
"""
import hashlib
import hmac

from odoo.tests.common import TransactionCase

from ..models.unifaun_webhook import verify_signature

#: Synthetic test secret (the real one must never be committed).
SECRET = 'whsec_TEST_only_not_a_real_secret_0000000000'
#: The raw body of the live Unifaun test event (239 bytes).
BODY = (
    b'{"id":"evt_test_01a2c13f-4149-78a2-ac32-889593beba76",'
    b'"subject":"ShipmentCreated",'
    b'"timestamp":"2026-12-29T10:01:17.8974566Z",'
    b'"webhook_id":"01a2c13f-05ea-7ab3-838f-e04689b153fe",'
    b'"data":{"test":true,"message":"This is a test webhook event"}}'
)
TIMESTAMP = '1798538478'
EXPECTED = 'e1a97235ee9bd053f5cae6e1585168d64b2437b43baa0da65202783ace1c41ae'
HEADER = 'sha256=' + EXPECTED


class TestUnifaunWebhookSignature(TransactionCase):

    def test_body_is_239_bytes(self):
        """Guard against a re-wrapped body silently changing the message."""
        self.assertEqual(len(BODY), 239)

    def test_expected_digest_matches_independent_hmac(self):
        calc = hmac.new(
            SECRET.encode(), TIMESTAMP.encode() + b'.' + BODY,
            hashlib.sha256).hexdigest()
        self.assertEqual(calc, EXPECTED)

    def test_valid_signature(self):
        self.assertTrue(verify_signature(
            SECRET, TIMESTAMP, BODY, HEADER))

    def test_wrong_secret(self):
        self.assertFalse(verify_signature(
            'whsec_somethingelse', TIMESTAMP, BODY, HEADER))

    def test_tampered_body(self):
        self.assertFalse(verify_signature(
            SECRET, TIMESTAMP, BODY + b' ', HEADER))

    def test_tampered_timestamp(self):
        self.assertFalse(verify_signature(
            SECRET, '1798538479', BODY, HEADER))

    def test_truncated_signature(self):
        self.assertFalse(verify_signature(
            SECRET, TIMESTAMP, BODY, 'sha256=' + EXPECTED[:-4]))

    def test_missing_header(self):
        self.assertFalse(verify_signature(SECRET, TIMESTAMP, BODY, ''))
        self.assertFalse(verify_signature(SECRET, TIMESTAMP, BODY, None))

    def test_header_without_prefix(self):
        self.assertFalse(verify_signature(
            SECRET, TIMESTAMP, BODY, EXPECTED))

    def test_wrong_prefix(self):
        self.assertFalse(verify_signature(
            SECRET, TIMESTAMP, BODY, 'sha1=' + EXPECTED))

    def test_missing_secret_or_timestamp(self):
        self.assertFalse(verify_signature('', TIMESTAMP, BODY, HEADER))
        self.assertFalse(verify_signature(SECRET, '', BODY, HEADER))
        self.assertFalse(verify_signature(SECRET, None, BODY, HEADER))

    def test_body_may_be_str(self):
        self.assertTrue(verify_signature(
            SECRET, TIMESTAMP, BODY.decode('utf-8'), HEADER))

    def test_old_timestamp_is_not_rejected(self):
        """An old timestamp is logged, never a rejection reason."""
        old = '1000000000'
        digest = hmac.new(
            SECRET.encode(), old.encode() + b'.' + BODY,
            hashlib.sha256).hexdigest()
        self.assertTrue(verify_signature(
            SECRET, old, BODY, 'sha256=' + digest))
