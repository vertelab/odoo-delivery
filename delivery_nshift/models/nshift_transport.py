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
"""``nshift.transport`` — the nShift booking, its lifecycle and its tracker.

One ``nshift.transport`` owns one nShift Go Shipment Booking (design.md
D2): it holds the booking id, the carrier serial, the tracker id and status,
the tracking link and the documents. A ``stock.picking`` has a Many2one to it
(``nshift_transport_id``) because a delivery can have more than one picking
while the booking has a life of its own.

Lifecycle (spec ``nshift-shipment`` "Bokningens livscykel"):

``draft``     created, not yet booked
``unclear``   a booking was attempted and nShift answered 502/504 — the
              booking may exist at the carrier. No automatic retry (D8).
``booked``    nShift answered with a booking id / tracker
``error``     nShift rejected the booking outright (400/401/403/422/...)
``voided``    the tracker was voided (or nShift reported VOID)

The tracker status is the harmonized state from nShift (spec
``nshift-tracking``): ``BOOKED``, ``DISPATCHED``, ``DELIVERED`` or ``VOID``.
It is separate from the booking state: a voided booking keeps its
documents and its status history.
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

#: The harmonized tracker statuses nShift Go sends (TrackerResponse.status).
NSHIFT_TRACKER_STATUSES = [
    ('BOOKED', 'Booked'),
    ('DISPATCHED', 'Dispatched'),
    ('DELIVERED', 'Delivered'),
    ('VOID', 'Void'),
]

#: The booking lifecycle.
NSHIFT_TRANSPORT_STATES = [
    ('draft', 'Draft'),
    ('unclear', 'Unclear (502/504)'),
    ('booked', 'Booked'),
    ('error', 'Error'),
    ('voided', 'Voided'),
]

#: Tracker statuses that end a booking's life: the tracker is gone.
TERMINAL_TRACKER_STATUSES = ('VOID',)


class NshiftTransport(models.Model):
    _name = 'nshift.transport'
    _description = 'nShift Go Shipment Booking'
    _order = 'id desc'
    _inherit = ['mail.thread', 'mail.activity.mixin']

    name = fields.Char(
        string='Reference', required=True, copy=False,
        help="Internal reference, e.g. the picking name.",
    )
    state = fields.Selection(
        NSHIFT_TRANSPORT_STATES, string='Booking State',
        default='draft', required=True, tracking=True, copy=False,
        help="Lifecycle of the booking: draft, booked, error, voided, or "
             "'unclear' when nShift answered 502/504 and the booking may "
             "exist at the carrier.",
    )
    picking_ids = fields.One2many(
        'stock.picking', 'nshift_transport_id', string='Transfers',
    )
    picking_id = fields.Many2one(
        'stock.picking', string='Transfer', copy=False, index=True,
        help="The transfer the booking was made from.",
    )
    carrier_id = fields.Many2one(
        'delivery.carrier', string='Delivery Method', copy=False,
        help="The nShift Go delivery method the booking was made with.",
    )
    shipment_booking_id = fields.Char(
        string='Shipment Booking ID', copy=False, index=True,
        help="nShift Shipment Booking id (ShipmentBookingResponse.id).",
    )
    serial = fields.Char(
        string='Tracking Number', copy=False,
        help="Serial number assigned by the carrier (ShipmentBookingResponse.serial).",
    )
    tracker_id = fields.Char(
        string='Tracker ID', copy=False, index=True,
        help="nShift Tracker id (TrackerResponse.id).",
    )
    tracker_status = fields.Selection(
        NSHIFT_TRACKER_STATUSES, string='Tracking Status', copy=False,
        tracking=True,
        help="Harmonized tracker status from nShift: BOOKED, DISPATCHED, "
             "DELIVERED or VOID.",
    )
    tracking_link = fields.Char(
        string='Tracking Link', compute='_compute_tracking_link', store=False,
        help="Link the customer can use to follow the shipment.",
    )
    document_ids = fields.One2many(
        'nshift.document', 'transport_id', string='Documents',
    )
    event_ids = fields.One2many(
        'nshift.event', 'transport_id', string='Events',
        help="Webhook events already processed for this booking (idempotency).",
    )
    last_status_message = fields.Text(
        string='Last Status Message', readonly=True, copy=False,
        help="Message from the last status change or error — e.g. why a "
             "booking is unclear or that the tracker was already voided.",
    )

    @api.depends('serial')
    def _compute_tracking_link(self):
        """The tracking link nShift exposes for the serial, when there is one.

        nShift Go does not put a tracking URL on the tracker; the tracking
        page of the carrier is reachable through the nShift tracking portal.
        The link is only useful once there is a serial.
        """
        for transport in self:
            transport.tracking_link = (
                'https://tracking.nshift.com/?search=%s' % transport.serial
                if transport.serial else False)

    @api.constrains('shipment_booking_id')
    def _check_single_booking(self):
        """One nShift booking id must not be attached to two transports."""
        for transport in self.filtered('shipment_booking_id'):
            duplicates = self.search([
                ('shipment_booking_id', '=', transport.shipment_booking_id),
                ('id', '!=', transport.id),
            ], limit=1)
            if duplicates:
                raise ValidationError(_(
                    "The nShift booking %s is already linked to another "
                    "transport." % transport.shipment_booking_id))

    def is_active_booking(self):
        """True when the booking is live at nShift (booked, not voided)."""
        self.ensure_one()
        return self.state == 'booked' and bool(self.shipment_booking_id)

    def action_nshift_poll_tracker(self):
        """Poll the tracker at nShift and update the status (7.4)."""
        self.ensure_one()
        return self.env['nshift.tracking'].button_poll_tracker(self)

    def action_nshift_fetch_documents(self):
        """Fetch and store the booking's documents (6.5)."""
        self.ensure_one()
        return self.env['nshift.booking'].button_fetch_documents(self)

    def action_nshift_void_tracker(self):
        """Void the tracker at nShift (6.6)."""
        self.ensure_one()
        return self.env['nshift.booking'].button_void_transport(self)

    # ------------------------------------------------------------------
    # Status transitions (tasks 7.3, 7.4)
    # ------------------------------------------------------------------
    def _nshift_set_tracker_status(self, status, message=None):
        """Apply a harmonized tracker status, idempotently.

        Returns ``True`` when the status changed. A repeated status leaves
        the record untouched — the second webhook payload is ignored
        (spec ``nshift-tracking`` "Idempotent eventhantering"). A ``VOID``
        also closes the booking in the booking lifecycle.
        """
        self.ensure_one()
        status = (status or '').strip().upper()
        valid = {value for value, _label in NSHIFT_TRACKER_STATUSES}
        if status not in valid:
            return False
        if self.tracker_status == status:
            return False
        values = {'tracker_status': status}
        if status in TERMINAL_TRACKER_STATUSES:
            values['state'] = 'voided'
        if message:
            values['last_status_message'] = message
        self.write(values)
        return True
