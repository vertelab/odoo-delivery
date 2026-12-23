# Delivery: Delivery Unifaun Base

Unifaun Online integration for Odoo 18.0 (ported from 14.0).

## Getting Unifaun Online credentials

1. Log in to **Unifaun Online**.
2. Go to **Maintenance → API keys**.
3. Create a key of type **Web Services (REST)**.
4. Copy the API key (used as the Basic-auth *username*) and the
   **password** you set for the key.

The API key is a single string used with Basic auth
(`Authorization: Basic base64(api_key:password)`).

> An Unifaun Online API key is **not** an nShift Go credential: the nShift Go
> OAuth pair (clientId/clientSecret + company-id) lives in the separate
> `delivery_nshift` module.

## Where the credentials live

Secrets are **never** written to `ir.config_parameter` by this module.

The secret hook `delivery.carrier._get_unifaun_secret()` resolves the
`(api_key, password)` pair in this order:

1. **keykeep** — the system of record on production. Credentials with
   purpose `unifaun_api_key` and `unifaun_password`.
2. **`res.company`** — `unifaun_api_key` / `unifaun_password`
   (`groups='base.group_system'`). This is what the Settings form writes.
   Intended for stage/dev where keykeep is not installed.
3. **`ir.config_parameter`** (`unifaun.api_key` / `unifaun.passwd`) — a
   legacy last resort. Read with a `_logger.warning` so existing instances
   keep working; values are never written back here.

The settings fields are shown masked (`password="True"`).

## Settings

**Settings → Inventory → Unifaun**:

| Field | Key (`ir.config_parameter`) |
|---|---|
| API-key | (secret — see above) |
| Password | (secret — see above) |
| URL | `unifaun.url` (default `https://api.unifaun.com/rs-extapi/v1`) |
| Package Contents | `unifaun.parcel_description` |
| Receiver Name | `unifaun.receiver_name_method` |
| Template id | `unifaun.templateid` |
| Automatic order tracking emails | `unifaun.sendemail` |

Use the **Test connection** button next to the URL to verify the
credentials (`GET <url>/stored-shipments?limit=1`, reports 401/403 as a failure).

## Porting notes (14.0 → 18.0)

* Views: `attrs=` / `states=` removed → `invisible`/`readonly` Python
  expressions; `<tree>` → `<list>`; `<openerp>` → `<odoo>`.
* `from odoo.exceptions import Warning` → `UserError`.
* `move_lines` → `move_ids` / `move_line_ids`; `product_qty` → `quantity`
  on `stock.move.line`.
* `_company_default_get` removed → `default=lambda self: self.env.company.id`.
* `delivery.product_packaging_delivery_form` gone → merged into the existing
  `product.product_packaging_form_view` override.
* `choose.delivery.package` moved to `stock_delivery` → `depends` updated.
* `verify=False` removed from outbound requests (TLS verification on).
* `is_unifaun` and `is_nshift` are mutually exclusive on a carrier.
* `mail.message` has no `type` field in 18.0 → `message_type='notification'`.
* Mail template fields: `subject` / `email_from` / `email_to` / `lang` are
  `inline_template` (`{{ expr }}`), while `body_html` is a `qweb` field
  (`t-out="..."`). The 14.0 `${...}` syntax left `lang` as the literal
  `${object.lang}` → *Invalid language code*.
* `werkzeug.urls.url_encode` does not exist → `urlencode`.
* `_get_unifaun_secret()` lives on `delivery.carrier` (not `stock.picking`).

## Carrier configuration (live-verified against the Unifaun API)

A carrier needs **all** of these to book successfully:

| Field | Example (P52) | Notes |
|---|---|---|
| Service Code | `P52` | must be **licensed** on the account |
| SenderPartners id | `PLAB` | `partnerData[].id` from the Unifaun sender card |
| Customer Number | `20913457` | `partnerData[].custNo` — the contract number |
| Print settings | `laser-a4` | required before Confirm Transport |

The two `senderPartners` values come from the sender record in **Unifaun
Online → Maintenance → Senders** (partner/agreement data per carrier).
Without them Unifaun rejects the booking with
`Party_CustNo, Mandatory value missing`.

Only the service codes licensed on the account work; others return
`NoLicenseForService`.

### Tracking number

Some services (e.g. **P52**, pallet) return `shipmentNo: null` and put the
traceable number on the parcel instead (`parcels[].parcelNo`). The module
falls back to `parcelNo`, so `carrier_tracking_ref` is populated either way.

### Label PDFs

Labels are only returned by `POST /stored-shipments/{id}/shipments` when the
account holds the **APIConnect** function with the **REST API Print** license
key (Help → Session → License keys). Without it the shipment is created with
`status: PRINTED` but `pdfs: []` — no error is raised.

### Track & trace URL

The URL is built from `unifaun_shipmentid` / `unifaun.order.shipmentid`. It
contains the API key as a query parameter (Unifaun's own contract) — do not
log it.
