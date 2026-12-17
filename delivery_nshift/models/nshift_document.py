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
"""``nshift.document`` — one document nShift generated for a booking.

nShift answers the document list as metadata only (``id``, ``documentType``,
``contentType``, ``mediaType``, ``pages``); the file itself is fetched with
``GET /v1/documents/{document-id}/data``. The row records what the document
is and points at the ``ir.attachment`` that holds the bytes.
"""

from odoo import fields, models

#: The document types nShift Go produces (Document.documentType).
NSHIFT_DOCUMENT_TYPES = [
    ('LABEL', 'Label'),
    ('CUSTOMS_DOCUMENT', 'Customs Document'),
    ('DANGEROUS_GOODS_DOCUMENT', 'Dangerous Goods Document'),
    ('DOCUMENT', 'Document'),
    ('MANIFEST_DOCUMENT', 'Manifest Document'),
]

#: The content types (Document.contentType).
NSHIFT_CONTENT_TYPES = [
    ('pdf', 'PDF'),
    ('zpl', 'ZPL'),
    ('png', 'PNG'),
]


class NshiftDocument(models.Model):
    _name = 'nshift.document'
    _description = 'nShift Go Document'
    _order = 'id desc'

    transport_id = fields.Many2one(
        'nshift.transport', string='Booking', required=True,
        ondelete='cascade', index=True,
    )
    document_id = fields.Char(
        string='nShift Document ID', copy=False, index=True,
        help="The document id nShift assigned (Document.id). Empty when "
             "the document came from a webhook without an id.",
    )
    document_type = fields.Selection(
        NSHIFT_DOCUMENT_TYPES, string='Document Type', required=True,
        default='LABEL',
    )
    content_type = fields.Selection(
        NSHIFT_CONTENT_TYPES, string='Format', default='pdf',
    )
    media_type = fields.Char(
        string='Media Type',
        help="e.g. laser-a4, thermo-104 (Document.mediaType).",
    )
    pages = fields.Integer(string='Pages')
    attachment_id = fields.Many2one(
        'ir.attachment', string='Attachment', ondelete='set null',
        help="The stored document file.",
    )
    filename = fields.Char(string='Filename')
