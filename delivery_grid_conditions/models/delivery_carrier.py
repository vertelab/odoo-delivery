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
"""The condition layer's view on ``delivery.carrier``.

``_get_price_from_picking()`` is Odoo's rule-selection loop: it walks
``price_rule_ids`` and takes the **first** rule whose built-in criterion holds
(first-match-wins). This module adds the condition check to the same loop, so
a rule is *skipped* — not selected — when one of its ``grid.condition`` rows
does not hold for the delivery being priced.

The delivery properties a condition may test come from
``_get_condition_context()``. It is the extension seam for everything Odoo's
base model does not know: an integration that can count parcels, or knows the
origin country, overrides it and adds those keys. The keys are the delivery's
properties, never a carrier's.
"""

from odoo import _, models
from odoo.exceptions import UserError
from odoo.tools.safe_eval import safe_eval

#: ``_get_price_from_picking()`` is handed the total, weight, volume and
#: quantity — not the destination country nor the number of parcels — so the
#: condition context reads those from the order in the environment context.
#: ``delivery.carrier._get_price_available(order)`` calls
#: ``_get_price_from_picking()``; the override below puts ``order`` in the
#: context for that call, so a caller that just asks for the price of an order
#: gets the country conditions it expects. A caller with no order at all gets
#: ``TO_COUNTRY`` unset and any ``TO_COUNTRY`` condition then fails to match
#: instead of matching by accident.
CONTEXT_ORDER_KEY = 'order'


class DeliveryCarrier(models.Model):
    _inherit = 'delivery.carrier'

    def _get_condition_context(self, total=0.0, weight=0.0, volume=0.0,
                               quantity=0.0, wv=0.0, order=None, **kwargs):
        """Build the context ``grid.condition`` rows are evaluated against.

        ``total``/``weight``/``volume``/``quantity``/``wv`` are the values
        ``_get_price_from_picking()`` was called with. ``kwargs`` carries what
        a subclass passes down — an integration that can count parcels passes
        ``parcel_quantity`` and ``parcel_weights`` here.

        The keys (a missing or ``None`` value means the parameter never
        matches) — the condition parameter names, so there is one spelling per
        concept:

        ``WEIGHT``
            total weight of the order;
        ``ALL_PARCEL_WEIGHT``
            weight of all parcels — the same figure as ``WEIGHT`` unless an
            integration supplies a separate parcel list;
        ``ANY_PARCEL_WEIGHT``
            the heaviest parcel (``None`` when no parcel list is known);
        ``PRICE``
            the order amount the delivery is priced on;
        ``PARCEL_QUANTITY``
            number of parcels. ``quantity`` is the number of product units,
            which is not the same thing — an integration that knows the real
            parcel count passes ``parcel_quantity`` here;
        ``TO_COUNTRY``
            ISO code of the destination country;
        ``FROM_COUNTRY``
            ISO code of the origin country (the warehouse's country).
        """
        context = self.env['grid.category']._empty_condition_context()
        context.update({
            'WEIGHT': weight or 0.0,
            'ALL_PARCEL_WEIGHT': weight or 0.0,
            'PRICE': total or 0.0,
        })
        order = order if order is not None else self.env.context.get(CONTEXT_ORDER_KEY)
        if order and not isinstance(order, models.BaseModel):
            # ``_get_price_from_picking()`` is sometimes called with the
            # order's id rather than the recordset.
            order = self.env['sale.order'].sudo().browse(int(order)).exists()
        if order:
            partner = order.partner_shipping_id or order.partner_id
            country = partner.country_id.code
            context['TO_COUNTRY'] = country.upper() if country else False
            warehouse = getattr(order, 'warehouse_id', None)
            origin = warehouse and warehouse.partner_id.country_id.code
            context['FROM_COUNTRY'] = origin.upper() if origin else False
        for key, value in kwargs.items():
            if value is None:
                continue
            context[key.upper()] = value
        return context

    def _rule_matches(self, rule, price_dict, context):
        """True when ``rule``'s built-in criterion *and* its conditions hold.

        The built-in half is the same comparison Odoo does
        (``safe_eval(variable + operator + max_value)`` over the price dict);
        the condition half is ``grid.category.match_rule()``.
        """
        if not safe_eval(rule.variable + rule.operator + str(rule.max_value),
                         price_dict):
            return False
        return self.env['grid.category'].match_rule(rule, context)

    def _get_price_available(self, order):
        """Price the order with the order in the condition context.

        Odoo's ``_get_price_available(order)`` computes the totals and calls
        ``_get_price_from_picking()`` without handing it the order, which is
        what the destination-country and origin-country conditions need. This
        is the one place where the order *is* known; it is put in the context
        for the duration of the call.
        """
        return super(
            DeliveryCarrier,
            self.with_context(**{CONTEXT_ORDER_KEY: order}),
        )._get_price_available(order)

    def _get_price_from_picking(self, total, weight, volume, quantity, wv=0.):
        price = 0.0
        criteria_found = False
        price_dict = self._get_price_dict(total, weight, volume, quantity, wv=wv)
        context = self._get_condition_context(
            total=total, weight=weight, volume=volume, quantity=quantity, wv=wv,
        )
        for line in self.price_rule_ids:
            if self._rule_matches(line, price_dict, context):
                price = line.list_base_price + line.list_price * price_dict[line.variable_factor]
                criteria_found = True
                break
        if not criteria_found:
            raise UserError(_("Not available for current order"))
        return price
