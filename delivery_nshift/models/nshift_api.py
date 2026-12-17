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
"""nShift Go API access — configuration, OAuth2 token cache and connection test.

The API is documented at https://api.nshiftgo.com/api-docs (OpenAPI 3.1,
v2.4.2). Authentication is OAuth2 client-credentials:

    POST /v1/accounts/{account-id}/tokens
    Authorization: Basic base64(clientId:clientSecret)
    {"grantType": "client_credentials"}

The response (``AuthorizationResponse``) carries ``accessToken`` (JWT),
``expiresAt`` (absolute time, **milliseconds**) and ``tokenType`` (Bearer).
Every later call uses ``Authorization: Bearer <accessToken>``.

Secrets never touch the database. ``clientId``/``clientSecret`` are read
through ``_get_nshift_secret()``; keykeep is the system of record on
production, and the hook exists so a deployment that keeps its credentials
somewhere else can override that one method.
"""

import base64
import hashlib
import json
import logging
from datetime import datetime, timedelta
from urllib.parse import quote

import requests

from odoo import _, api, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

#: nShift Go production host. ``nshift_environment`` (STAGING / PRODUCTION /
#: DEMO) is the ``mode`` on carrier definitions and service definitions, not
#: a different host.
NSHIFT_API_BASE_URL = 'https://api.nshiftgo.com'

#: Seconds to wait for the API. nShift Go is a booking API: a slow reply is
#: worse than a fast failure, the caller retries or reports.
DEFAULT_TIMEOUT = 30

#: Renew the cached token this long before ``expiresAt`` so it cannot expire
#: between the validity check and the request that uses it.
TOKEN_EXPIRY_MARGIN = timedelta(minutes=5)

#: ``grantType`` in ``AuthorizationRequest``. The schema allows this value
#: only.
GRANT_TYPE = 'client_credentials'

#: ``ir.config_parameter`` keys for the non-secret configuration. These are
#: the only nShift settings this module persists.
PARAM_ACCOUNT_ID = 'delivery_nshift.account_id'
PARAM_SHIPMENT_CHANNEL_ID = 'delivery_nshift.shipment_channel_id'
PARAM_ENVIRONMENT = 'delivery_nshift.environment'

#: The ``mode`` of carrier definitions and service definitions.
NSHIFT_ENVIRONMENTS = [
    ('STAGING', 'Staging'),
    ('PRODUCTION', 'Production'),
    ('DEMO', 'Demo'),
]
DEFAULT_ENVIRONMENT = 'STAGING'


class NshiftApiError(UserError):
    """A nShift Go call failed. A ``UserError`` so the UI shows it."""


class NshiftConfigError(NshiftApiError):
    """nShift is not configured (missing or invalid settings)."""


class NshiftAuthError(NshiftApiError):
    """nShift rejected the credentials (HTTP 401/403)."""


class NshiftApi(models.AbstractModel):
    """nShift Go client: settings lookup, token cache and HTTP helpers."""

    _name = 'nshift.api'
    _description = 'nShift Go API'

    # ------------------------------------------------------------------
    # Configuration (non-secret; ir.config_parameter)
    # ------------------------------------------------------------------
    @api.model
    def _get_base_url(self):
        """Return the nShift Go base URL without a trailing slash."""
        base_url = self.env['ir.config_parameter'].sudo().get_param(
            'delivery_nshift.base_url', default=NSHIFT_API_BASE_URL,
        )
        return (base_url or NSHIFT_API_BASE_URL).strip().rstrip('/')

    @api.model
    def _get_account_id(self):
        return (self.env['ir.config_parameter'].sudo().get_param(
            PARAM_ACCOUNT_ID, default='') or '').strip()

    @api.model
    def _get_shipment_channel_id(self):
        return (self.env['ir.config_parameter'].sudo().get_param(
            PARAM_SHIPMENT_CHANNEL_ID, default='') or '').strip()

    @api.model
    def _get_environment(self):
        environment = (self.env['ir.config_parameter'].sudo().get_param(
            PARAM_ENVIRONMENT, default=DEFAULT_ENVIRONMENT) or '').strip()
        return environment or DEFAULT_ENVIRONMENT

    # ------------------------------------------------------------------
    # Secrets — keykeep is the system of record on production
    # ------------------------------------------------------------------
    @api.model
    def _get_nshift_secret(self):
        """Return ``(client_id, client_secret)`` for the nShift account.

        **This is the secret hook.** keykeep is the system of record on
        production, where the pair is stored as the credentials with purpose
        ``nshift_client_id`` and ``nshift_client_secret``. This method is the
        only place in the module that knows where the secret comes from: a
        deployment whose credential store looks different (environment file,
        vault) overrides it. The secret is never written to
        ``ir.config_parameter`` or to a field.

        Returns ``(False, False)`` when no credential is configured.
        """
        if 'keykeep.credential' not in self.env:
            return False, False
        keykeep = self.env['keykeep.credential'].sudo()
        values = []
        for purpose in ('nshift_client_id', 'nshift_client_secret'):
            credential = keykeep.search([('purpose', '=', purpose)], limit=1)
            if not credential:
                values.append(False)
                continue
            try:
                # system=True writes the keykeep audit entry — a secret read
                # is an event worth logging, that is the point of keykeep.
                values.append(credential._read_encrypted('key_value', system=True) or False)
            except Exception:  # noqa: BLE001 - a broken credential must not crash the shell
                _logger.warning(
                    "Could not read the nShift credential %r from keykeep.",
                    purpose, exc_info=True,
                )
                values.append(False)
        return tuple(values)

    # ------------------------------------------------------------------
    # Token cache (design.md D7)
    # ------------------------------------------------------------------
    @api.model
    def _nshift_token_cache_key(self):
        """Key the cached token by account and credential fingerprint.

        A rotated clientSecret then invalidates the cache without a separate
        flush, and two accounts on one database never share a token entry.
        """
        client_id, client_secret = self._get_nshift_secret()
        credential = '%s:%s:%s' % (
            self._get_account_id(), client_id or '', client_secret or '')
        fingerprint = hashlib.sha256(credential.encode('utf-8')).hexdigest()[:32]
        return 'delivery_nshift.token.%s.%s' % (self._get_account_id() or '_', fingerprint)

    @api.model
    def _nshift_cached_token(self):
        """Return ``(access_token, expires_at)`` from the cache, else ``(False, False)``."""
        raw = self.env['ir.config_parameter'].sudo().get_param(
            self._nshift_token_cache_key(), default='') or ''
        if not raw:
            return False, False
        try:
            cached = json.loads(raw)
            access_token = cached.get('accessToken') or False
            expires_at = int(cached.get('expiresAt') or 0)
        except (ValueError, TypeError, AttributeError):
            _logger.warning("Discarding an unreadable nShift token cache entry.")
            return False, False
        if not access_token or not expires_at:
            return False, False
        return access_token, expires_at

    @api.model
    def _nshift_store_token(self, access_token, expires_at):
        self.env['ir.config_parameter'].sudo().set_param(
            self._nshift_token_cache_key(),
            json.dumps({'accessToken': access_token, 'expiresAt': int(expires_at)}),
        )

    @api.model
    def _nshift_clear_token(self):
        self.env['ir.config_parameter'].sudo().set_param(
            self._nshift_token_cache_key(), '',
        )

    @api.model
    def _nshift_token_is_valid(self, expires_at, now_ms=None):
        """True when a token expiring at ``expires_at`` (ms) is still usable."""
        if not expires_at:
            return False
        if now_ms is None:
            now_ms = int(datetime.now().timestamp() * 1000)
        return int(expires_at) - int(now_ms) > TOKEN_EXPIRY_MARGIN.total_seconds() * 1000

    @api.model
    def _nshift_default_expiry(self):
        """Fallback ``expiresAt`` (ms) when an answer carries none.

        The OpenAPI schema always returns ``expiresAt``. 4 h is the platform
        property documented in design.md D7; this only keeps the cache
        usable if a proxy strips the field.
        """
        return int((datetime.now() + timedelta(hours=4)).timestamp() * 1000)

    # ------------------------------------------------------------------
    # Token
    # ------------------------------------------------------------------
    @api.model
    def _nshift_get_token(self, force=False):
        """Return a valid Account token, fetching one when needed.

        The token is cached together with its ``expiresAt`` and renewed
        proactively before it expires (design.md D7): a cached token is
        reused only while it stays valid for another ``TOKEN_EXPIRY_MARGIN``.
        """
        if not force:
            access_token, expires_at = self._nshift_cached_token()
            if access_token and self._nshift_token_is_valid(expires_at):
                return access_token
        return self._nshift_fetch_token()['accessToken']

    @api.model
    def _nshift_fetch_token(self):
        """``POST /v1/accounts/{account-id}/tokens`` — OAuth2 client-credentials.

        Returns the ``AuthorizationResponse`` dict and caches the token.
        """
        account_id = self._get_account_id()
        if not account_id:
            raise NshiftConfigError(_(
                "nShift: account-id is missing. Set it in Settings → Inventory → "
                "nShift Go."
            ))
        client_id, client_secret = self._get_nshift_secret()
        if not client_id or not client_secret:
            raise NshiftConfigError(_(
                "nShift: clientId/clientSecret are missing. On production they "
                "are the keykeep credentials 'nshift_client_id' and "
                "'nshift_client_secret'."
            ))
        payload = self._nshift_request(
            'POST',
            '/v1/accounts/%s/tokens' % quote(account_id, safe=''),
            json={'grantType': GRANT_TYPE},
            basic_auth=(client_id, client_secret),
            use_token=False,
            raise_auth_error=True,
        )
        access_token = payload.get('accessToken')
        if not access_token:
            raise NshiftApiError(_(
                "nShift: the token endpoint returned no accessToken. Check the "
                "account-id and the client credentials."
            ))
        expires_at = int(payload.get('expiresAt') or 0) or self._nshift_default_expiry()
        self._nshift_store_token(access_token, expires_at)
        return payload

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------
    @api.model
    def _nshift_request(self, method, path, *, json=None, params=None,
                        basic_auth=None, use_token=True, raise_auth_error=False):
        """Perform a request against nShift Go.

        ``path`` is relative to the base URL (``/v1/...``). ``basic_auth``
        carries the client credentials for the token endpoint; all other
        calls use the cached Account token. A 401/403 on a token call drops
        the token and retries once with a fresh one (design.md Risks: token
        expiry mid-call).

        ``raise_auth_error`` is the token endpoint's contract: a 401/403
        there means the credentials are wrong and is reported as
        ``NshiftAuthError``. Everywhere else a 401/403 is re-raised after the
        retry without blame, because the token may have just expired.
        """
        url = '%s%s' % (self._get_base_url(), path)
        response = None
        for attempt in range(2):
            headers = {'Accept': 'application/json'}
            if use_token:
                headers['Authorization'] = 'Bearer %s' % self._nshift_get_token(
                    force=attempt > 0)
            response = self._nshift_send(
                method, url, headers=headers, json=json, params=params,
                auth=basic_auth,
            )
            if (response.status_code in (401, 403) and use_token
                    and attempt == 0):
                _logger.info(
                    "nShift: %s %s answered %s — retrying with a fresh token.",
                    method, url, response.status_code,
                )
                self._nshift_clear_token()
                continue
            break
        if response.status_code in (401, 403):
            if raise_auth_error:
                raise NshiftAuthError(_(
                    "nShift rejected the credentials (HTTP %s). Check the "
                    "account-id and the clientId/clientSecret."
                ) % response.status_code)
        if response.status_code == 429:
            raise NshiftApiError(_(
                "nShift rate limit reached (HTTP 429). Try again in %s seconds."
            ) % (response.headers.get('Retry-After') or 'a few'))
        if response.status_code >= 400:
            raise NshiftApiError(_(
                "nShift answered HTTP %(status)s on %(method)s %(path)s: %(detail)s"
            ) % {
                'status': response.status_code,
                'method': method,
                'path': path,
                'detail': self._nshift_error_detail(response),
            })
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            raise NshiftApiError(_(
                "nShift answered %s on %s %s with a body that is not JSON."
            ) % (response.status_code, method, path))

    @api.model
    def _nshift_send(self, method, url, *, headers, json=None, params=None, auth=None):
        """Single transport call — the seam tests mock.

        Returns the ``requests.Response``. Kept apart from
        ``_nshift_request()`` so a test only replaces this one method (rule
        3: no real external HTTP in tests).
        """
        _logger.debug("nShift: %s %s", method, url)
        return requests.request(
            method, url, headers=headers, json=json, params=params,
            auth=auth, timeout=DEFAULT_TIMEOUT,
        )

    @api.model
    def _nshift_error_detail(self, response):
        """Pick the most specific message out of a nShift error answer."""
        try:
            payload = response.json()
        except ValueError:
            return (response.text or '')[:200]
        if isinstance(payload, dict):
            for key in ('message', 'detail', 'error_description', 'error', 'title'):
                value = payload.get(key)
                if value:
                    return str(value)
        return str(payload)[:200]

    # ------------------------------------------------------------------
    # Connection test (task 2.4)
    # ------------------------------------------------------------------
    @api.model
    def _nshift_connection_test(self):
        """Test the configuration: token + ``GET /v1/carriers``.

        Returns ``{'ok': bool, 'message': str, 'carriers': [...]}``.
        Configuration and API errors become ``ok=False`` with the reason, so
        the settings button can show a notification instead of a traceback.
        """
        try:
            self._nshift_get_token(force=True)
            carriers = self._nshift_get_carriers()
        except NshiftApiError as exc:
            return {'ok': False, 'message': str(exc), 'carriers': []}
        return {
            'ok': True,
            'message': _("Connected to nShift Go. %s carrier(s) available.") % len(carriers),
            'carriers': carriers,
        }

    @api.model
    def _nshift_get_carriers(self):
        """``GET /v1/carriers`` — the carriers available to the account."""
        payload = self._nshift_request('GET', '/v1/carriers')
        if isinstance(payload, list):
            return payload
        return payload.get('items') or payload.get('carriers') or []

    # ------------------------------------------------------------------
    # Delivery options and zones (task 5.1)
    # ------------------------------------------------------------------
    @api.model
    def _nshift_get_delivery_options(self, carrier_definition_id=None,
                                     service_definition_id=None):
        """``GET /v1/delivery-options`` — the delivery options of the account.

        The carrier/service definition ids narrow the answer to the options
        of one delivery method when they are set; nShift filters on them or
        ignores them depending on the account setup, so an unfiltered answer
        is still filtered client side by ``_nshift_filter_options()``.
        """
        params = {}
        if carrier_definition_id:
            params['carrierDefinitionId'] = carrier_definition_id
        if service_definition_id:
            params['serviceDefinitionId'] = service_definition_id
        payload = self._nshift_request(
            'GET', '/v1/delivery-options', params=params or None,
        )
        options = payload if isinstance(payload, list) else (
            payload.get('items') or payload.get('deliveryOptions')
            or payload.get('options') or [])
        return self._nshift_filter_options(
            options, carrier_definition_id, service_definition_id)

    @api.model
    def _nshift_filter_options(self, options, carrier_definition_id=None,
                               service_definition_id=None):
        """Keep the options that belong to the requested definitions.

        An option that answers none of the definition keys is kept — it is
        the unfiltered answer of an account where the filter is server side.
        """
        result = []
        for option in options or []:
            option_carrier = (option.get('carrierDefinitionId')
                              or option.get('carrierDefinition') or '')
            option_service = (option.get('serviceDefinitionId')
                              or option.get('serviceDefinition') or '')
            if carrier_definition_id and option_carrier and \
                    option_carrier != carrier_definition_id:
                continue
            if service_definition_id and option_service and \
                    option_service != service_definition_id:
                continue
            result.append(option)
        return result

    @api.model
    def _nshift_get_delivery_option_zones(self):
        """``GET /v1/delivery-options/zones`` — the zones of the account."""
        payload = self._nshift_request('GET', '/v1/delivery-options/zones')
        if isinstance(payload, list):
            return payload
        return payload.get('items') or payload.get('zones') or []

# vim:expandtab:smartindent:tabstop=4:softtabstop=4:shiftwidth=4:
