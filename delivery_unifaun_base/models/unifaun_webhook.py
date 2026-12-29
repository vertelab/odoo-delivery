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
"""Unifaun/nShift Delivery webhook configuration and received events.

Webhooks live in the **Order Management API** (``https://oms.unifaun.com/api``)
and are signed with HMAC-SHA256 over ``timestamp + "." + raw_body`` using the
``signingSecret`` returned when the webhook is created.
"""
import hashlib
import hmac
import uuid

from psycopg2 import IntegrityError

from odoo import api, fields, models, _

import logging
_logger = logging.getLogger(__name__)

DEFAULT_SUBJECTS = 'SHIPMENT_CREATED,ORDER_CREATED,ORDER_UPDATED,ORDER_DELETED'

#: The Order Management API takes a single subject per webhook (a list is
#: rejected with 400) and returns a per-webhook signingSecret.
WEBHOOK_SUBJECTS = [
    ('SHIPMENT_CREATED', 'Shipment created'),
    ('ORDER_CREATED', 'Order created'),
    ('ORDER_UPDATED', 'Order updated'),
    ('ORDER_DELETED', 'Order deleted'),
]

EVENT_STATUSES = [
    ('new', 'New'),
    ('processed', 'Processed'),
    ('test', 'Test event'),
    ('unmatched', 'Unmatched'),
    ('unknown', 'Unknown subject'),
    ('error', 'Error'),
]


def verify_signature(secret, timestamp, raw_body, signature_header):
    """Verify an nShift Delivery webhook signature.

    ``signature_header`` is the value of ``X-Nshift-Signature-256`` and is
    expected to look like ``sha256=<hex>``. The HMAC is computed over
    ``timestamp + "." + raw_body`` using the ``signingSecret`` exactly as it
    was given to us (including its ``whsec_`` prefix).
    """
    if not secret or not timestamp or not signature_header:
        return False
    header = signature_header.strip()
    if not header.startswith('sha256='):
        return False
    received = header[len('sha256='):].strip()
    if not received:
        return False
    payload = timestamp.encode('utf-8') + b'.' + (
        raw_body if isinstance(raw_body, bytes) else (raw_body or '').encode('utf-8'))
    expected = hmac.new(
        secret.encode('utf-8'), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received)


class UnifaunWebhookConfig(models.Model):
    _name = 'unifaun.webhook.config'
    _description = 'Unifaun Webhook Configuration'
    _rec_name = 'company_id'

    company_id = fields.Many2one(
        comodel_name='res.company', string='Company', required=True,
        default=lambda self: self.env.company, ondelete='cascade')
    token = fields.Char(
        string='Endpoint token', required=True, default=lambda self: uuid.uuid4().hex,
        help="Random token in the endpoint path. A wrong token answers 404 "
             "before any secret is touched.")
    order_channel_ids = fields.Char(
        string='Order channel ids',
        help="Comma-separated Unifaun order channel ids the webhook applies to.")
    subjects = fields.Char(
        string='Subjects', default=DEFAULT_SUBJECTS,
        help="Comma-separated webhook subjects to subscribe to.")
    active = fields.Boolean(string='Active', default=True)
    last_event_at = fields.Datetime(string='Last event received')
    webhook_ids = fields.One2many(
        comodel_name='unifaun.webhook', inverse_name='config_id',
        string='Webhooks',
        help="One Unifaun webhook per subject, each with its own signing secret.")

    _sql_constraints = [
        ('company_uniq', 'unique(company_id)',
         'Only one Unifaun webhook configuration per company is allowed.'),
    ]

    @api.model
    def _get_for_company(self, company):
        """Return (and create on demand) the config row for ``company``."""
        config = self.sudo().search([('company_id', '=', company.id)], limit=1)
        if not config:
            config = self.sudo().create({'company_id': company.id})
        return config

    def _get_endpoint_url(self):
        """The HTTPS URL Unifaun should POST to.

        Built from ``web.base.url`` — the standard Odoo mechanism for "the
        URL this database is reachable at".

        Watch out when a stage database is cloned from production: the
        parameter keeps the production URL unless it is corrected, so the
        URL printed here can point at a host that does not serve this
        instance. Fix ``web.base.url`` in the stage database rather than
        hard-coding a URL in the module.
        """
        self.ensure_one()
        base = (self.env['ir.config_parameter'].sudo()
                .get_param('web.base.url') or '').rstrip('/')
        return '%s/unifaun/webhook/%s/%s' % (
            base, self.company_id.id, self.token)

    def _get_subject_list(self):
        self.ensure_one()
        return [s.strip() for s in (self.subjects or '').split(',') if s.strip()]

    def _get_channel_id_list(self):
        self.ensure_one()
        return [c.strip() for c in (self.order_channel_ids or '').split(',') if c.strip()]

    def _get_all_secrets(self):
        """Every signing secret that may have signed an incoming payload.

        Each Unifaun webhook has its **own** ``signingSecret``, and the payload
        subject cannot be trusted until the signature is verified — so all
        active secrets are returned and the caller tries each one. The
        keykeep / ``res.company`` fallback is included for installations that
        manage one secret centrally.
        """
        self.ensure_one()
        secrets = []
        for webhook in self.webhook_ids:
            if webhook.signing_secret:
                secrets.append(webhook.signing_secret)
        company_secret = self.company_id._get_unifaun_webhook_secret()
        if company_secret and company_secret not in secrets:
            secrets.append(company_secret)
        return secrets


class UnifaunWebhook(models.Model):
    _name = 'unifaun.webhook'
    _description = 'Unifaun Webhook'
    _rec_name = 'subject'
    _order = 'subject'

    config_id = fields.Many2one(
        comodel_name='unifaun.webhook.config', string='Configuration',
        required=True, ondelete='cascade')
    company_id = fields.Many2one(
        related='config_id.company_id', string='Company', store=True,
        readonly=True)
    subject = fields.Selection(
        string='Subject', selection=WEBHOOK_SUBJECTS, required=True)
    webhook_id = fields.Char(
        string='Webhook id', help="The webhook id in Unifaun.")
    signing_secret = fields.Char(
        string='Signing secret', groups='base.group_system',
        help="Per-webhook HMAC secret (whsec_...). Never shown to users "
             "without the system group.")
    label = fields.Char(string='Label')


class UnifaunWebhookEvent(models.Model):
    _name = 'unifaun.webhook.event'
    _description = 'Unifaun Webhook Event'
    _order = 'received_at desc, id desc'
    _rec_name = 'event_id'

    event_id = fields.Char(
        string='Event id', required=True, index=True,
        help="The event id from the payload. Unique: a duplicate delivery "
             "is absorbed without side effects.")
    subject = fields.Char(string='Subject')
    received_at = fields.Datetime(
        string='Received', default=fields.Datetime.now, required=True)
    payload = fields.Text(string='Payload', help="Raw request body (for audit).")
    status = fields.Selection(
        string='Status', selection=EVENT_STATUSES, default='new', required=True)
    picking_id = fields.Many2one(
        comodel_name='stock.picking', string='Picking', ondelete='set null')
    picking_name = fields.Char(string='Picking name')
    note = fields.Text(string='Note')

    _sql_constraints = [
        ('event_id_uniq', 'unique(event_id)',
         'This Unifaun webhook event has already been received.'),
    ]

    # ------------------------------------------------------------------
    # Processing
    # ------------------------------------------------------------------
    @api.model
    def _process_payload(self, config, payload, raw_text=None):
        """Store and act on one verified webhook payload.

        Returns the created event, or ``False`` when the event was a
        duplicate (already received). Never raises for a duplicate: two
        workers may receive the same event concurrently and the unique
        constraint is the arbiter.
        """
        # A test event carries no meaningful id; make one up so it is still
        # stored and visible, without colliding with real events.
        event_id = (payload.get('id') or payload.get('eventId') or
                    'test-%s' % uuid.uuid4().hex)
        raw_subject = payload.get('subject') or ''
        subject = self._normalize_subject(raw_subject)
        data = payload.get('data') or {}

        status, picking, note = self._classify(subject, data)

        try:
            with self.env.cr.savepoint():
                event = self.create({
                    'event_id': event_id,
                    'subject': subject,
                    'payload': raw_text or '',
                    'status': status,
                    'picking_id': picking.id if picking else False,
                    'picking_name': picking.name if picking else False,
                    'note': note,
                })
        except IntegrityError:
            # Two deliveries of the same event: the first one won.
            return False

        config.sudo().write({'last_event_at': fields.Datetime.now()})
        return event

    @api.model
    def _normalize_subject(self, subject):
        """Normalise a payload subject to the subscription enum form.

        The **subscription** enum is ``SHIPMENT_CREATED`` but the **payload**
        carries ``ShipmentCreated`` (verified live 2026-12-29). Both spellings —
        and anything in between — are mapped to the canonical form.
        """
        if not subject:
            return ''
        # CamelCase -> SNAKE_CASE, then upper.
        out = []
        for i, ch in enumerate(subject):
            if ch.isupper() and i and not subject[i - 1].isupper() \
                    and subject[i - 1] != '_':
                out.append('_')
            out.append(ch)
        return ''.join(out).replace(' ', '_').replace('-', '_').upper()

    @api.model
    def _classify(self, subject, data):
        """Decide the status, the matching picking and a note."""
        subject = self._normalize_subject(subject)
        if subject == 'SHIPMENT_CREATED':
            if data.get('test'):
                return 'test', None, _("Test event from Unifaun.")
            picking = self._match_picking(data)
            if not picking:
                _logger.warning(
                    "Unifaun webhook: no picking matches orderNo %r",
                    data.get('orderNo'))
                return 'unmatched', None, _(
                    "No picking matched orderNo %s.") % data.get('orderNo')
            tracking = self._tracking_from_data(data)
            vals = {}
            if tracking and picking.carrier_tracking_ref != tracking:
                vals['carrier_tracking_ref'] = tracking
            shipment_id = data.get('shipmentId') or data.get('id')
            if shipment_id:
                vals['unifaun_shipmentid'] = str(shipment_id)
            if vals:
                picking.write(vals)
            # Keep the related unifaun.order in sync, like the REST confirmation does.
            if shipment_id and picking.unifaun_id:
                picking.unifaun_id.write({'shipmentid': str(shipment_id)})
            return 'processed', picking, tracking and _(
                "Tracking set to %s.") % tracking or False
        if subject in ('ORDER_CREATED', 'ORDER_UPDATED', 'ORDER_DELETED'):
            return 'processed', None, _(
                "Order event recorded (no picking change).")
        if subject:
            _logger.warning("Unifaun webhook: unknown subject %r", subject)
        return 'unknown', None, _("Unknown subject %s.") % subject

    @api.model
    def _match_picking(self, data):
        """Match an event to a picking, by picking name then order name."""
        order_no = data.get('orderNo')
        if not order_no:
            return self.env['stock.picking']
        picking = self.env['stock.picking'].sudo().search(
            [('name', '=', order_no)], limit=1)
        if picking:
            return picking
        order = self.env['unifaun.order'].sudo().search(
            [('name', '=', order_no)], limit=1)
        return order.picking_ids[:1] if order else self.env['stock.picking']

    @api.model
    def _tracking_from_data(self, data):
        """The traceable number: shipmentNo, else the parcels' parcelNo.

        P52 (and other pallet services) leave shipmentNo null and return the
        traceable number on the parcel instead.
        """
        tracking = data.get('shipmentNo')
        if not tracking:
            tracking = ', '.join(
                p.get('parcelNo') for p in (data.get('parcels') or [])
                if p.get('parcelNo'))
        return tracking or False
