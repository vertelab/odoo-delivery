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
"""nShift Go webhook endpoint (task 7.2).

``POST /nshift/webhook`` receives the Event Channel's events. Every request is
verified: HMAC-SHA256 over the **raw request body** with the shared secret
must match ``X-Nshift-Signature`` (spec ``nshift-tracking`` "Verifiering av
webhook"). An unverified request is rejected before anything is written.
"""

import json
import logging

from odoo import http
from odoo.http import request

_logger = logging.getLogger(__name__)


class NshiftWebhook(http.Controller):

    @http.route(
        '/nshift/webhook',
        type='http', auth='none', methods=['POST'], csrf=False,
    )
    def nshift_webhook(self, **kwargs):
        """Receive and verify one nShift event, then process it."""
        raw_body = request.httprequest.get_data()
        signature = request.httprequest.headers.get('X-Nshift-Signature')
        tracking = request.env['nshift.tracking'].sudo()
        if not tracking.verify_signature(raw_body, signature):
            _logger.warning(
                "nShift webhook rejected: missing or invalid X-Nshift-Signature.")
            return request.make_response(
                'invalid signature', status=401,
                headers=[('Content-Type', 'text/plain')])
        try:
            payload = json.loads(raw_body.decode('utf-8') or '{}')
        except ValueError:
            return request.make_response(
                'invalid JSON', status=400,
                headers=[('Content-Type', 'text/plain')])
        result = tracking.process_event(payload)
        return request.make_response(
            json.dumps({
                'processed': result.get('processed', False),
                'reason': result.get('reason', ''),
            }),
            status=200,
            headers=[('Content-Type', 'application/json')],
        )
