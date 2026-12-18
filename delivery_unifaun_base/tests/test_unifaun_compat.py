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
#    along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
##############################################################################
"""18.0 API compatibility guards for the ported Unifaun module.

These tests catch the regressions that broke the 14.0 code on 18.0: removed
fields, removed attrs/states, the deleted ``delivery.product_packaging_delivery_form``
view and the ``Warning`` exception class that became ``UserError``.
"""

from odoo.tests.common import TransactionCase


class TestUnifaun18Compatibility(TransactionCase):

    def test_models_exist(self):
        for model in (
            'res.unifaun.code', 'unifaun.package', 'unifaun.package.line',
            'unifaun.order', 'unifaun.parcel.weight',
            'delivery.carrier.unifaun.param',
            'delivery.carrier.unifaun.print_settings', 'product.ul.unifaun_code',
            'stock.picking.unifaun.param', 'stock.picking.unifaun.pdf',
            'stock.picking.unifaun.status',
        ):
            self.assertIn(model, self.env, model)

    def test_removed_18_0_api_is_not_used(self):
        """No view still declares attrs/states/<tree> or a tree view_mode."""
        cr = self.env.cr
        cr.execute("""
            SELECT name FROM ir_ui_view
            WHERE (arch_db::text LIKE '%attrs=%' OR arch_db::text LIKE '%states=%'
                   OR arch_db::text LIKE '%<tree%')
              AND (arch_db::text LIKE '%is_unifaun%'
                   OR arch_db::text LIKE '%unifaun%')
        """)
        bad = cr.fetchall()
        self.assertFalse(bad, 'views still use removed 18.0 syntax: %s' % bad)

    def test_warning_is_usererror(self):
        """The module imports UserError, never the removed Warning class."""
        import odoo.addons.delivery_unifaun_base.models.delivery as d
        self.assertTrue(hasattr(d, 'UserError'))
        self.assertFalse(hasattr(d, 'Warning'))

    def test_picking_has_move_ids_not_move_lines(self):
        picking = self.env['stock.picking']
        self.assertIn('move_ids', picking._fields)
        self.assertNotIn('move_lines', picking._fields)

    def test_stock_move_fields_are_18_0(self):
        """stock.move has product_uom_qty and no legacy move_lines on picking."""
        self.assertIn('product_uom_qty', self.env['stock.move']._fields)
        self.assertNotIn('move_lines', self.env['stock.picking']._fields)

    def test_move_line_uses_quantity(self):
        self.assertIn('quantity', self.env['stock.move.line']._fields)
        self.assertNotIn('product_qty', self.env['stock.move.line']._fields)

    def test_packaging_view_anchor_is_18_0(self):
        """The merged packaging view inherits an 18.0 view that exists."""
        view = self.env.ref('delivery_unifaun_base.product_packaging_form_view',
                            raise_if_not_found=False)
        self.assertTrue(view, 'packaging view missing after merge')
        self.assertEqual(view.inherit_id.model, 'product.packaging')
