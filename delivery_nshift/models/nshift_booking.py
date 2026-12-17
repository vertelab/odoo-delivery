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
"""Booking, documents and cancellation against nShift Go (tasks 6.3–6.6).

``book_picking(picking)`` builds the inline booking payload (design.md D1)
and posts it to ``POST /v1/shipment-bookings/inline``. The answer fills the
``nshift.transport``: ``shipment_booking_id``, ``serial`` and the tracker.

Errors (design.md D8):

* 502/504 -> the booking may exist at the carrier. The transport is marked
  ``unclear`` and the user is told to check nShift before booking again. No
  automatic retry.
* anything else -> the transport is marked ``error`` with nShift's message.

A booking is never made for a picking that already has an active booking
("Dubbelbokning förhindras") nor for one that is not ready ("Bokning kräver
färdig leverans").
"""

import logging

from odoo import _, api, models
from odoo.exceptions import UserError

from .nshift_api import NshiftApiError, NshiftUnclearError

_logger = logging.getLogger(__name__)

#: The document types nShift's booking answer lists by default.
DEFAULT_DOCUMENT_TYPE = 'LABEL'


class NshiftBooking(models.AbstractModel):
    _name = 'nshift.booking'
    _description = 'nShift Go Booking'

    # ------------------------------------------------------------------
    # Task 6.3 — book a picking
    # ------------------------------------------------------------------
    @api.model
    def book_picking(self, picking):
        """Book ``picking`` at nShift Go and return its ``nshift.transport``.

        The transport exists before the API call so that a 502/504 leaves a
        visible record marked ``unclear`` — the person looking at the
        transfer sees that the outcome is unknown, not nothing.
        """
        picking.ensure_one()
        if not picking.carrier_id or not picking.carrier_id.is_nshift:
            raise UserError(_(
                "Transfer %s has no nShift Go delivery method.") % picking.name)
        if picking.state not in ('assigned', 'done'):
            raise UserError(_(
                "Transfer %s is not ready to ship (state: %s)."
            ) % (picking.name, picking.state))
        if self._has_active_booking(picking):
            raise UserError(_(
                "Transfer %s already has an nShift booking.") % picking.name)
        transport = self.env['nshift.transport'].create({
            'name': picking.name,
            'picking_id': picking.id,
            'carrier_id': picking.carrier_id.id,
        })
        self._book_transport(transport)
        return transport

    @api.model
    def _has_active_booking(self, picking):
        """True when the picking, or a transport on it, is already booked."""
        if picking.nshift_transport_id and (
                picking.nshift_transport_id.state in ('booked', 'unclear')):
            return True
        return bool(self.env['nshift.transport'].search_count([
            ('picking_id', '=', picking.id),
            ('state', 'in', ('booked', 'unclear')),
        ]))

    @api.model
    def _book_transport(self, transport):
        """Call nShift with the inline booking and write the answer back."""
        payload = self.build_inline_payload(transport)
        api_model = self.env['nshift.api']
        try:
            answer = api_model._nshift_book_shipment(payload)
        except NshiftUnclearError as exc:
            # D8: the booking may exist at the carrier. No retry.
            transport.write({
                'state': 'unclear',
                'last_status_message': str(exc),
            })
            picking = transport.picking_id
            if picking:
                picking.message_post(body=_(
                    "nShift booking is unclear (HTTP %(status)s). The booking "
                    "may have been created at the carrier — check nShift Go "
                    "before booking again.\n\n%(detail)s"
                ) % {'status': exc.status_code, 'detail': exc})
            raise UserError(str(exc))
        except NshiftApiError as exc:
            transport.write({
                'state': 'error',
                'last_status_message': str(exc),
            })
            raise
        self._apply_booking_answer(transport, answer)
        return transport

    @api.model
    def _apply_booking_answer(self, transport, answer):
        """Write shipment_booking_id, serial and the tracker onto the transport."""
        answer = answer or {}
        tracker = answer.get('tracker') or {}
        transport.write({
            'state': 'booked',
            'shipment_booking_id': answer.get('id') or transport.shipment_booking_id,
            'serial': answer.get('serial') or transport.serial,
            'tracker_id': tracker.get('id') or transport.tracker_id,
            'tracker_status': (tracker.get('status') or 'BOOKED').upper(),
            'last_status_message': False,
        })
        picking = transport.picking_id
        if picking:
            picking.write({
                'carrier_tracking_ref': transport.serial or False,
                'nshift_transport_id': transport.id,
            })
        return transport

    # ------------------------------------------------------------------
    # Building the inline booking payload (design.md D1)
    # ------------------------------------------------------------------
    @api.model
    def build_inline_payload(self, transport):
        """The ``InlineShipmentBooking`` body for the transport's picking."""
        picking = transport.picking_id
        carrier = transport.carrier_id or picking.carrier_id
        api_model = self.env['nshift.api']
        payload = {
            'shipmentChannelId': api_model._get_shipment_channel_id(),
            'carrierDefinitionId': carrier.nshift_carrier_definition_id,
            'serviceDefinitionId': carrier.nshift_service_definition_id,
            'parties': self._build_parties(picking),
            'parcels': self._build_parcels(picking),
        }
        return payload

    @api.model
    def _build_parties(self, picking):
        """Sender (warehouse company) and receiver (picking contact)."""
        company = picking.company_id
        sender = self._party_from_partner(
            company.partner_id or picking.picking_type_id.warehouse_id.partner_id,
            'SENDER')
        receiver = self._party_from_partner(picking.partner_id, 'RECEIVER')
        return [sender, receiver]

    @api.model
    def _party_from_partner(self, partner, role):
        """An ``InlineParty`` for one partner."""
        return {
            'type': 'ADDRESS',
            'roles': [role],
            'address': {'location': self._location_from_partner(partner)},
        }

    @api.model
    def _location_from_partner(self, partner):
        """The ``Location`` (required fields: city, countryCode, postalCode,
        streetName) of a partner."""
        return {
            'streetName': partner.street or '',
            'city': partner.city or '',
            'postalCode': partner.zip or '',
            'countryCode': partner.country_id.code or '',
        }

    @api.model
    def _build_parcels(self, picking):
        """The parcels: one per package, or one for the bulk weight."""
        packages = picking.move_line_ids.result_package_id
        if packages:
            return [self._parcel_from_package(package) for package in packages]
        weight = picking.shipping_weight or picking.weight or 0.0
        return [{
            'weight': weight,
            'weightUnit': 'KG',
        }]

    @api.model
    def _parcel_from_package(self, package):
        """An ``InlineParcel`` with the package's weight and dimensions."""
        parcel = {
            'reference': package.name or '',
            'weight': package.shipping_weight or package.weight or 0.0,
            'weightUnit': 'KG',
        }
        return parcel

    # ------------------------------------------------------------------
    # Task 6.5 — documents
    # ------------------------------------------------------------------
    def fetch_documents(self, transport=None):
        """Fetch the booking's documents and store each as an attachment (6.5).

        ``POST /v1/shipment-bookings/{id}/documents`` returns metadata per
        document; each file is then fetched with
        ``GET /v1/documents/{document-id}/data`` and stored as an
        ``ir.attachment`` linked to the transport's picking (and visible on
        the transport through ``nshift.document``).
        """
        transports = transport or self.env['nshift.transport'].search([
            ('state', '=', 'booked'), ('shipment_booking_id', '!=', False)])
        for one in transports:
            self._fetch_transport_documents(one)
        return transports

    def _fetch_transport_documents(self, transport):
        """Generate and store the documents of one booked transport."""
        transport.ensure_one()
        if not transport.shipment_booking_id:
            raise UserError(_("This booking has no shipment booking id yet."))
        api_model = self.env['nshift.api']
        documents = api_model._nshift_fetch_booking_documents(
            transport.shipment_booking_id)
        for metadata in documents:
            self._store_document(transport, metadata)
        return transport.document_ids

    def _store_document(self, transport, metadata):
        """Fetch one document's bytes and store it as an ``ir.attachment``."""
        document_id = metadata.get('id')
        document_type = (metadata.get('documentType') or DEFAULT_DOCUMENT_TYPE).upper()
        content_type = metadata.get('contentType') or 'pdf'
        api_model = self.env['nshift.api']
        filename = self._document_filename(transport, document_type, content_type)
        existing = transport.document_ids.filtered(
            lambda doc: document_id and doc.document_id == document_id)
        if document_id:
            data = api_model._nshift_get_document_data(document_id).content
        else:
            data = b''
        attachment = self.env['ir.attachment'].sudo().create({
            'name': filename,
            'type': 'binary',
            # _nshift_get_document_data() returns the raw document bytes
            # (PDF/ZPL/PNG), not base64 — use ``raw``, not ``datas``.
            'raw': data,
            'res_model': 'nshift.transport',
            'res_id': transport.id,
            'mimetype': self._document_mimetype(content_type),
        })
        values = {
            'transport_id': transport.id,
            'document_id': document_id or False,
            'document_type': document_type,
            'content_type': content_type,
            'media_type': metadata.get('mediaType') or False,
            'pages': metadata.get('pages') or 0,
            'attachment_id': attachment.id,
            'filename': filename,
        }
        if existing:
            existing.write(values)
            return existing
        return self.env['nshift.document'].create(values)

    @api.model
    def _document_filename(self, transport, document_type, content_type):
        return '%s-%s.%s' % (
            transport.serial or transport.name or 'nshift',
            document_type.lower(), content_type or 'pdf')

    @api.model
    def _document_mimetype(self, content_type):
        return {
            'pdf': 'application/pdf',
            'zpl': 'application/octet-stream',
            'png': 'image/png',
        }.get(content_type or 'pdf', 'application/octet-stream')

    # ------------------------------------------------------------------
    # Task 6.6 — void the tracker
    # ------------------------------------------------------------------
    def void_transport(self, transport):
        """Void the tracker of a booked transport (6.6).

        ``DELETE /v1/trackers/{tracker-id}``. Already-voided (or already
        gone) is answered with a clear message rather than an exception
        traceback — the spec asks the user to be told.
        """
        transport.ensure_one()
        if transport.state == 'voided' or transport.tracker_status == 'VOID':
            return {
                'ok': False,
                'message': _("The booking %s is already voided.") % transport.name,
            }
        if not transport.tracker_id:
            raise UserError(_(
                "Booking %s has no tracker to void.") % transport.name)
        api_model = self.env['nshift.api']
        try:
            api_model._nshift_void_tracker(transport.tracker_id)
        except Exception as exc:  # NshiftNotFoundError or NshiftApiError
            if getattr(exc, 'status_code', None) in (404, 409):
                transport.write({
                    'state': 'voided',
                    'tracker_status': 'VOID',
                    'last_status_message': str(exc),
                })
                return {
                    'ok': False,
                    'message': _(
                        "The booking %s was already voided at nShift.") % transport.name,
                }
            raise
        transport.write({
            'state': 'voided',
            'tracker_status': 'VOID',
            'last_status_message': _("Tracker voided at nShift."),
        })
        return {
            'ok': True,
            'message': _("Booking %s was voided.") % transport.name,
        }

    def button_void_transport(self, transport):
        """Button wrapper around ``void_transport()`` for the transport form."""
        transport.ensure_one()
        result = self.void_transport(transport)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('nShift void'),
                'message': result['message'],
                'type': 'success' if result['ok'] else 'warning',
                'sticky': not result['ok'],
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def button_fetch_documents(self, transport):
        """Button wrapper around ``fetch_documents()`` for the transport form."""
        transport.ensure_one()
        self._fetch_transport_documents(transport)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('nShift documents'),
                'message': _("%s document(s) fetched.") % len(transport.document_ids),
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
