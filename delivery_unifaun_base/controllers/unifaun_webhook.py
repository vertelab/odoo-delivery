# -*- coding: utf-8 -*-
##############################################################################
#
#    Odoo, Open Source Enterprise Management Solution, third party addon
#    Copyright (C) 2026- Vertel Sverige AB (<https://vertel.se>).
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
"""Unifaun/nShift Delivery webhook endpoint.

POST /unifaun/webhook/<company_id>/<token>

The endpoint is deliberately ``type='http'`` (not ``json``): the HMAC
signature is computed over the **raw** request body, so the body must be read
untouched before any parsing.

Response contract:

* Unknown company/token → **404**, before any secret is even looked at.
* No configured secret, or a signature that matches none of the company's
  active secrets → **401** (so the failure is visible in Unifaun's delivery
  log instead of looking like a success).
* Valid signature → **200** ``{"received": true}`` always, also for test
  events, unmatched pickings and unknown subjects. Anything else makes
  Unifaun retry, and a retry cannot succeed for those cases.

Secrets are never logged. The only value ever logged is the timestamp age.
"""
import json
import time

from odoo import http
from odoo.http import request

import logging
_logger = logging.getLogger(__name__)


class UnifaunWebhookController(http.Controller):

    @http.route(
        '/unifaun/webhook/<int:company_id>/<string:token>',
        type='http', auth='public', methods=['POST'], csrf=False,
        save_session=False)
    def unifaun_webhook(self, company_id, token, **kwargs):
        # 1. Raw body first — the signature covers the exact bytes sent.
        raw = request.httprequest.get_data() or b''

        # 2. Resolve the configuration by company + token. A wrong token
        #    answers 404 without touching any secret.
        config = request.env['unifaun.webhook.config'].sudo().search([
            ('company_id', '=', company_id), ('token', '=', token),
        ], limit=1)
        if not config:
            _logger.warning(
                "Unifaun webhook: unknown company/token (company_id=%s)",
                company_id)
            return request.make_response('', status=404)

        # 3. Try every active secret. The payload subject is not trusted
        #    until the signature is verified, and each Unifaun webhook has
        #    its own signingSecret — so all of them are tried.
        secrets = config._get_all_secrets()
        if not secrets:
            _logger.warning(
                "Unifaun webhook: no signing secret configured for company "
                "%s. Create the webhooks or set the secret first.",
                config.company_id.name)
            return request.make_response('', status=401)

        timestamp = request.httprequest.headers.get('X-Nshift-Timestamp', '')
        signature = request.httprequest.headers.get('X-Nshift-Signature-256', '')

        # Old timestamps are logged but not rejected: Unifaun retries a
        # failed delivery for hours/days and a retry carries the original
        # timestamp. A replay is harmless because the event_id is unique.
        try:
            age = int(time.time()) - int(timestamp)
            _logger.debug("Unifaun webhook: signature timestamp age %ss", age)
        except (TypeError, ValueError):
            age = None

        from odoo.addons.delivery_unifaun_base.models.unifaun_webhook import (
            verify_signature)
        matched_secret = False
        for secret in secrets:
            if verify_signature(secret, timestamp, raw, signature):
                matched_secret = secret
                break
        if not matched_secret:
            _logger.warning(
                "Unifaun webhook: signature did not match any active secret "
                "(company_id=%s, timestamp_age=%s)", company_id, age)
            return request.make_response('', status=401)

        # 4. Parse and store. Malformed JSON after a valid signature is
        #    still a 200: retrying will not fix the payload.
        try:
            payload = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            _logger.warning(
                "Unifaun webhook: valid signature but unparseable JSON "
                "(company_id=%s)", company_id)
            return request.make_response(
                json.dumps({'received': True}),
                headers={'Content-Type': 'application/json'})

        Event = request.env['unifaun.webhook.event'].sudo()
        created = Event._process_payload(config, payload, raw.decode('utf-8', 'replace'))
        if created is False:
            _logger.info(
                "Unifaun webhook: duplicate event %s ignored",
                payload.get('id'))
        return request.make_response(
            json.dumps({'received': True}),
            headers={'Content-Type': 'application/json'})
