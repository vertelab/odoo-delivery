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
"""The nShift booking on a ``stock.picking`` (task 6.2).

``nshift_transport_id`` is the Many2one to the booking (design.md D2). A
picking that already has a booking is not booked again: the booking button
is only offered while there is none, and ``action_nshift_book()`` is the
server-side guard that says no either way.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    nshift_transport_id = fields.Many2one(
        'nshift.transport', string='nShift Booking', copy=False,
        index=True,
        help="The nShift Go Shipment Booking for this transfer.",
    )
    nshift_tracking_status = fields.Selection(
        related='nshift_transport_id.tracker_status',
        string='nShift Tracking',
    )
    nshift_serial = fields.Char(
        related='nshift_transport_id.serial',
        string='nShift Tracking Number',
    )
    nshift_is_ready_to_book = fields.Boolean(
        compute='_compute_nshift_is_ready_to_book',
        help="True when the transfer is ready to ship and can be booked at "
             "nShift Go: outgoing move, assigned (or done), an nShift "
             "delivery method, and no booking yet.",
    )

    @api.depends('state', 'carrier_id.is_nshift', 'nshift_transport_id')
    def _compute_nshift_is_ready_to_book(self):
        for picking in self:
            picking.nshift_is_ready_to_book = bool(
                picking.carrier_id
                and picking.carrier_id.is_nshift
                and picking.state in ('assigned', 'done')
                and not picking.nshift_transport_id)

    def action_nshift_book(self):
        """Book this transfer at nShift Go (task 6.3).

        The booking is made by ``nshift.booking``; the button just refuses
        the cases the user would otherwise find out the hard way (not an
        nShift delivery, not ready, already booked) and turns the resulting
        booking into the wizard action that opens it.
        """
        self.ensure_one()
        if not self.carrier_id or not self.carrier_id.is_nshift:
            raise UserError(_(
                "Transfer %s has no nShift Go delivery method."
            ) % self.name)
        if self.state not in ('assigned', 'done'):
            raise UserError(_(
                "Transfer %s is not ready to ship (state: %s)."
            ) % (self.name, self.state))
        if self.nshift_transport_id:
            raise UserError(_(
                "Transfer %s already has an nShift booking (%s)."
            ) % (self.name, self.nshift_transport_id.name))
        transport = self.env['nshift.booking'].book_picking(self)
        return {
            'type': 'ir.actions.act_window',
            'name': _('nShift Booking'),
            'res_model': 'nshift.transport',
            'res_id': transport.id,
            'view_mode': 'form',
            'target': 'current',
        }
