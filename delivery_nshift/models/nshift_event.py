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
"""``nshift.event`` — one processed nShift event, keyed by nShift's eventId.

The webhook contract (spec ``nshift-tracking`` "Idempotent eventhantering"):
the same event may arrive more than once, and the second one must not change
the booking's status again. The ``event_id`` is nShift's own identifier
(``GoEventEnvelope.eventId``); a unique index on it makes the second delivery
a lookup that finds the row and stops.
"""

from odoo import fields, models

#: The event topics this module subscribes to (design.md D5).
NSHIFT_EVENT_TOPICS = ['TRACKER', 'SHIPMENT_BOOKING', 'DOCUMENT']


class NshiftEvent(models.Model):
    _name = 'nshift.event'
    _description = 'nShift Go Event'
    _order = 'id desc'

    event_id = fields.Char(
        string='Event ID', required=True, copy=False, index=True,
        help="nShift GoEventEnvelope.eventId — what makes processing idempotent.",
    )
    topic = fields.Char(string='Topic', copy=False)
    event_type = fields.Char(string='Event Type', copy=False)
    entity_id = fields.Char(string='Entity ID', copy=False, index=True)
    entity_type = fields.Char(string='Entity Type', copy=False)
    occurred_at = fields.Char(string='Occurred At', copy=False)
    transport_id = fields.Many2one(
        'nshift.transport', string='Booking', ondelete='set null', index=True,
    )
    payload = fields.Text(
        string='Payload', copy=False,
        help="The raw event body, kept for troubleshooting.",
    )
    status_applied = fields.Char(
        string='Status Applied', copy=False,
        help="The tracker status this event set, when it changed anything.",
    )

    _sql_constraints = [
        ('nshift_event_unique', 'unique(event_id)',
         'An nShift event can only be processed once.'),
    ]
