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
"""Unifaun/nShift Delivery Order Management API client (JWT).

Webhooks live in the **Order Management API** (``https://oms.unifaun.com/api``),
which does not accept the Basic auth used by the Shipment API. Instead the
same API-key (Id + Secret Id) is exchanged for a JWT at

    GET https://api.unifaun.com/rs-extapi/v1/sessions/jwt   (HTTP Basic)

The token is valid for 12 hours and is sent as ``Authorization: Bearer ...``.

The token is a credential: it is cached **in process** (keyed on db, company
and a fingerprint of the API-key) and is never written to
``ir.config_parameter`` nor logged.
"""
import hashlib
import json
import time

import requests
from requests.auth import HTTPBasicAuth

from odoo import _, models

import logging
_logger = logging.getLogger(__name__)

OMS_BASE = 'https://oms.unifaun.com/api'
JWT_PATH = '/sessions/jwt'
#: The token is valid for 12 h; refresh a little before it expires.
JWT_TTL_SECONDS = 11 * 3600


#: In-process JWT cache: {(db, company_id, api_key_fingerprint): (token, expires_at)}
_JWT_CACHE = {}


def _fingerprint(api_key):
    return hashlib.sha256((api_key or '').encode('utf-8')).hexdigest()[:8]


def _cache_key(env, company_id, api_key):
    return (env.cr.dbname, company_id, _fingerprint(api_key))


def clear_jwt_cache(env=None, company_id=None):
    """Drop cached tokens (used by tests and on a 401)."""
    if env is None:
        _JWT_CACHE.clear()
        return
    for key in list(_JWT_CACHE):
        if company_id is None or key[1] == company_id:
            _JWT_CACHE.pop(key, None)


class UnifaunOmsClient(models.AbstractModel):
    _name = 'unifaun.oms.client'
    _description = 'Unifaun Order Management API client'

    # ------------------------------------------------------------------
    # JWT
    # ------------------------------------------------------------------
    def _unifaun_jwt(self, api_key, password, company_id, force=False):
        """Return a cached or freshly fetched JWT.

        ``force=True`` ignores the cache (used after a 401). Returns
        ``(token, error)`` where ``token`` is ``None`` when the exchange
        failed.
        """
        key = _cache_key(self.env, company_id, api_key)
        if not force:
            cached = _JWT_CACHE.get(key)
            if cached and cached[1] > time.time():
                return cached[0], None

        url = (self.env['ir.config_parameter'].sudo()
               .get_param('unifaun.url') or '').rstrip('/')
        if not url:
            return None, _("Unifaun URL is not configured.")
        try:
            response = requests.get(
                url + JWT_PATH,
                headers={'content-type': 'application/json'},
                auth=HTTPBasicAuth(api_key, password),
                timeout=20,
            )
        except Exception as e:  # noqa: BLE001 - report, do not crash the caller
            _logger.warning("Could not reach Unifaun for a JWT: %s", e)
            return None, _("Could not reach Unifaun: %s") % e
        if response.status_code < 200 or response.status_code >= 300:
            _logger.warning(
                "Unifaun JWT request failed with HTTP %s",
                response.status_code)
            return None, _("Unifaun answered HTTP %s when fetching a token.")
        try:
            token = (response.json() or {}).get('token')
        except Exception:  # noqa: BLE001 - malformed answer must not crash
            token = None
        if not token:
            return None, _("Unifaun did not return a token.")
        _JWT_CACHE[key] = (token, time.time() + JWT_TTL_SECONDS)
        return token, None

    # ------------------------------------------------------------------
    # Generic call
    # ------------------------------------------------------------------
    def _oms_request(self, method, path, payload=None, params=None,
                     api_key=None, password=None, company_id=None):
        """Call the Order Management API.

        Returns ``(True, data)`` on success and ``(False, error)`` otherwise.
        A 401 triggers exactly one token refresh and retry; the bearer token
        is never logged.
        """
        carrier = self.env['delivery.carrier']
        if api_key is None or password is None:
            api_key, password = carrier._get_unifaun_secret()
        if not api_key or not password:
            return False, _("No Unifaun API-key/password configured.")
        if company_id is None:
            company_id = self.env.company.id

        url = OMS_BASE + path
        for attempt in (1, 2):
            token, error = self._unifaun_jwt(
                api_key, password, company_id, force=(attempt == 2))
            if not token:
                return False, error
            headers = {
                'Authorization': 'Bearer %s' % token,
                'content-type': 'application/json',
                'accept': 'application/json',
            }
            try:
                response = requests.request(
                    method, url, headers=headers,
                    data=json.dumps(payload) if payload is not None else None,
                    params=params, timeout=30)
            except Exception as e:  # noqa: BLE001 - report, do not crash
                _logger.warning("Could not reach the Unifaun OMS API: %s", e)
                return False, _("Could not reach Unifaun: %s") % e
            if response.status_code == 401 and attempt == 1:
                clear_jwt_cache(self.env, company_id)
                continue
            if response.status_code < 200 or response.status_code >= 300:
                _logger.warning(
                    "Unifaun OMS %s %s answered HTTP %s",
                    method, path, response.status_code)
                return False, _("Unifaun answered HTTP %s: %s") % (
                    response.status_code, (response.text or '')[:300])
            if response.status_code == 204 or not (response.text or '').strip():
                return True, {}
            try:
                return True, response.json()
            except Exception:  # noqa: BLE001
                return True, {}
        return False, _("Unifaun OMS request failed after a token refresh.")

    # ------------------------------------------------------------------
    # Endpoints
    # ------------------------------------------------------------------
    def _oms_list_order_channels(self):
        return self._oms_request('GET', '/order-channels')

    def _oms_list_webhooks(self):
        return self._oms_request('GET', '/webhooks')

    def _oms_get_webhook(self, webhook_id):
        return self._oms_request('GET', '/webhooks/%s' % webhook_id)

    def _oms_create_webhook(self, url, subject, channel_ids, label=None):
        """Create one webhook.

        The API takes a **single** ``subject`` (enum: ``ORDER_CREATED``,
        ``ORDER_UPDATED``, ``ORDER_DELETED``, ``SHIPMENT_CREATED``) and
        returns a **per-webhook** ``signingSecret``. Subscribing to four
        subjects therefore means four webhooks, each with its own secret.
        """
        payload = {
            'url': url,
            'subject': subject,
            'label': label or 'Odoo',
            'orderChannelIds': list(channel_ids or []),
        }
        return self._oms_request('POST', '/webhooks', payload=payload)

    def _oms_delete_webhook(self, webhook_id):
        return self._oms_request('DELETE', '/webhooks/%s' % webhook_id)

    def _oms_test_webhook(self, webhook_id):
        return self._oms_request('POST', '/webhooks/%s/test' % webhook_id)

    def _oms_rotate_secret(self, webhook_id):
        return self._oms_request('POST', '/webhooks/%s/secret' % webhook_id)

    def _oms_list_webhook_events(self, webhook_id, limit=None):
        params = {}
        if limit:
            params['limit'] = limit
        return self._oms_request(
            'GET', '/webhooks/%s/events' % webhook_id, params=params or None)
