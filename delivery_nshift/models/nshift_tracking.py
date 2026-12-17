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
"""Tracking: Event Channel setup, webhook events and manual polling (7.1–7.4).

Webhook is first-hand (design.md D5): an Event Channel at nShift posts the
events to ``/nshift/webhook`` and the controller verifies the signature with
the shared secret before ``process_event()`` touches a booking. Polling is the
fallback: the ``poll_tracker()`` button asks ``GET /v1/trackers/{id}`` for the
current state.

Events are processed idempotently: nShift's ``eventId`` is stored as an
``nshift.event`` row, and a second delivery of the same id is a lookup that
stops (spec ``nshift-tracking`` "Idempotent eventhantering").
"""

import hashlib
import hmac
import json
import logging

from odoo import _, api, models
from odoo.exceptions import UserError

from .nshift_event import NSHIFT_EVENT_TOPICS

_logger = logging.getLogger(__name__)

#: Header nShift signs webhook bodies in (securitySchemes.webhookSignatureAuth).
SIGNATURE_HEADER = 'X-Nshift-Signature'

#: Topics the Event Channel is created with (design.md D5).
DEFAULT_EVENT_TOPICS = list(NSHIFT_EVENT_TOPICS)

#: The tracker status a status-changing event carries in its payload, if any.
STATUS_KEYS = ('status', 'trackerStatus', 'newStatus')


class NshiftTracking(models.AbstractModel):
    _name = 'nshift.tracking'
    _description = 'nShift Go Tracking'

    # ------------------------------------------------------------------
    # Task 7.1 — create the Event Channel
    # ------------------------------------------------------------------
    @api.model
    def create_event_channel(self, webhook_url=None, name=None, topics=None):
        """Create the nShift Event Channel for the webhook (7.1).

        The secret nShift generates on creation is handed to the keykeep
        hook (``_store_nshift_webhook_secret()``). With keykeep not installed
        the secret is returned in the result for the operator to store
        manually — it is never written to ``ir.config_parameter`` or a field.

        Returns ``{'ok': bool, 'channel_id': str, 'message': str,
        'secret': str|False}``.
        """
        api_model = self.env['nshift.api']
        webhook_url = webhook_url or self._default_webhook_url()
        topics = topics or DEFAULT_EVENT_TOPICS
        name = name or _('nShift Go webhook')
        if not webhook_url:
            raise UserError(_(
                "nShift: no webhook URL. Set web.base.url or pass one."))
        channel = api_model._nshift_create_event_channel(
            name, topics, webhook_url)
        secret = (channel.get('webhook') or {}).get('secret') or False
        stored = bool(secret) and api_model._store_nshift_webhook_secret(secret)
        message = _(
            "Event Channel %s created for topics: %s."
        ) % (channel.get('id'), ', '.join(topics))
        if secret and not stored:
            message += _(
                " The webhook secret must be stored in keykeep "
                "(purpose nshift_webhook_secret) — on production it is "
                "written there automatically.")
        return {
            'ok': True,
            'channel_id': channel.get('id') or False,
            'name': channel.get('name') or name,
            'topics': channel.get('topics') or topics,
            'message': message,
            'secret': secret,
            'secret_stored': stored,
        }

    @api.model
    def _default_webhook_url(self):
        """The webhook URL for this instance: ``web.base.url`` + the route."""
        base_url = self.env['ir.config_parameter'].sudo().get_param(
            'web.base.url') or ''
        if not base_url:
            return False
        return '%s/nshift/webhook' % base_url.rstrip('/')

    # ------------------------------------------------------------------
    # Task 7.2 — verify the webhook signature
    # ------------------------------------------------------------------
    @api.model
    def verify_signature(self, raw_body, signature, secret=None):
        """True when ``signature`` is HMAC-SHA256 of ``raw_body`` under secret.

        ``raw_body`` is the exact bytes received (never a re-serialised
        dict: a re-serialisation changes the bytes and defeats the HMAC).
        The comparison is constant-time. A missing secret or signature is a
        failure, never a pass.
        """
        if secret is None:
            secret = self.env['nshift.api']._get_nshift_webhook_secret()
        if not secret or not signature:
            return False
        if isinstance(raw_body, str):
            raw_body = raw_body.encode('utf-8')
        expected = hmac.new(
            secret.encode('utf-8'), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature.strip().lower())

    @api.model
    def signature_header(self, raw_body, secret):
        """Compute the ``X-Nshift-Signature`` value — used by tests and tools."""
        if isinstance(raw_body, str):
            raw_body = raw_body.encode('utf-8')
        return hmac.new(
            secret.encode('utf-8'), raw_body, hashlib.sha256).hexdigest()

    # ------------------------------------------------------------------
    # Task 7.3 — process a verified webhook event, idempotently
    # ------------------------------------------------------------------
    @api.model
    def process_event(self, payload):
        """Apply one verified nShift event to its booking (7.3).

        ``payload`` is the decoded ``GoEventEnvelope``. Returns
        ``{'processed': bool, 'reason': str, 'transport_id': int|False}``.

        Idempotency: the event id is stored on ``nshift.event``; a second
        delivery of the same id is ignored. A status that the booking already
        has is also ignored, without writing — the spec wants a duplicate
        event to be safely ignored.
        """
        payload = payload or {}
        event_id = payload.get('eventId')
        if not event_id:
            return {'processed': False, 'reason': 'no eventId', 'transport_id': False}
        existing = self.env['nshift.event'].search(
            [('event_id', '=', event_id)], limit=1)
        if existing:
            return {
                'processed': False,
                'reason': 'duplicate event',
                'transport_id': existing.transport_id.id or False,
            }
        transport = self._find_transport_for_event(payload)
        event = self.env['nshift.event'].create({
            'event_id': event_id,
            'topic': payload.get('topic') or False,
            'event_type': payload.get('type') or False,
            'entity_id': payload.get('entityId') or False,
            'entity_type': payload.get('entityType') or False,
            'occurred_at': payload.get('occurredAt') or False,
            'transport_id': transport.id or False,
            'payload': json.dumps(payload, sort_keys=True),
        })
        if not transport:
            return {'processed': False, 'reason': 'no matching booking',
                    'transport_id': False}
        status = self._status_from_event(payload)
        if status and transport._nshift_set_tracker_status(status):
            event.status_applied = status
        return {'processed': True, 'reason': status or 'event recorded',
                'transport_id': transport.id}

    @api.model
    def _find_transport_for_event(self, payload):
        """The booking an event belongs to, by tracker or booking id."""
        entity_id = payload.get('entityId')
        if not entity_id:
            return self.env['nshift.transport'].browse()
        Transport = self.env['nshift.transport']
        return (
            Transport.search([('tracker_id', '=', entity_id)], limit=1)
            or Transport.search([('shipment_booking_id', '=', entity_id)], limit=1)
        )

    @api.model
    def _status_from_event(self, payload):
        """The harmonized tracker status an event payload carries, if any."""
        for key in STATUS_KEYS:
            value = payload.get(key)
            if value:
                return str(value).strip().upper()
        # The status may sit inside the event's own data/entity payload.
        for container in ('data', 'payload', 'tracker', 'shipmentBooking'):
            inner = payload.get(container)
            if isinstance(inner, dict):
                for key in STATUS_KEYS:
                    value = inner.get(key)
                    if value:
                        return str(value).strip().upper()
        return False

    # ------------------------------------------------------------------
    # Task 7.4 — manual polling
    # ------------------------------------------------------------------
    def poll_tracker(self, transport):
        """Fetch the tracker from nShift and update the booking (7.4).

        Returns ``{'changed': bool, 'status': str, 'message': str}``. When
        nShift answers with the status the booking already has, nothing is
        written and the message says so ("Polling utan ändring").
        """
        transport.ensure_one()
        if not transport.tracker_id:
            raise UserError(_(
                "Booking %s has no tracker id to poll.") % transport.name)
        api_model = self.env['nshift.api']
        tracker = api_model._nshift_get_tracker(transport.tracker_id)
        status = (tracker.get('status') or '').strip().upper()
        if not status:
            return {'changed': False, 'status': transport.tracker_status or False,
                    'message': _("nShift returned no tracker status.")}
        changed = transport._nshift_set_tracker_status(status)
        if not changed:
            return {
                'changed': False,
                'status': status,
                'message': _("No change: the tracker is still %s.") % status,
            }
        return {
            'changed': True,
            'status': status,
            'message': _("Tracker status updated to %s.") % status,
        }

    def button_poll_tracker(self, transport):
        """Polling button on the transport form (7.4)."""
        transport.ensure_one()
        result = self.poll_tracker(transport)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('nShift tracking'),
                'message': result['message'],
                'type': 'success' if result['changed'] else 'info',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
