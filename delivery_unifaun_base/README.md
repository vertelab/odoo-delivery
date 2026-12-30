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
| Print settings | `thermo-190` | required before Confirm Transport — see *Label PDFs* |

The two `senderPartners` values come from the sender record in **Unifaun
Online → Maintenance → Senders** (partner/agreement data per carrier).
Without them Unifaun rejects the booking with
`Party_CustNo, Mandatory value missing`.

Only the service codes licensed on the account work; others return
`NoLicenseForService`.

### PostNord service codes

All 33 codes are shipped as `delivery.carrier` records (data file, all
active so the admin can pick them). The account was probed live for every
one of them (2026-12-30):

| Group | Codes | Live result |
|---|---|---|
| **Books today** | `P52`, `P18`, `P17`, `P19`, `P19BOX` | `READY` — these five have `unifaun_sender = PLAB` / `unifaun_customer_no = 20913457` set and are proven end to end |
| **No customer number** | `BREVPOST`, `BREVPOSTINT`, `BEXPD`, `BREV`, `BREKD`, `BREKEX`, `BREKDR`, `BREKI`, `BVAL`, `P34`, `PUE`, `PUENO`, `PUA` | `CustNoNotMandatory` — the account has no agreement for these; the Letter services reject a customer number and still demand one |
| **No license** | `P31`, `DPD`, `PNL330`, `P15`, `P14` | `NoLicenseForService` (P15/P14 additionally `NoRoute`) — the carriers existed before the service codes were added |
| **No route** | `P17DPD`, `P91`, `P18DPD`, `P24`, `P20`, `P24DPD`, `P84`, `P83`, `P88CR`, `P19DPD` | `NoRoute` (and `SmsOrEmailMandatory` for the return services) |

The account has exactly one `partnerData` entry on the sender card
(sender 1549052, `PLAB` / `20913457`), which is why the other agreements
cannot be created from here — they have to be ordered from Unifaun/nShift
support.

### Readable booking errors

`POST /stored-shipments` answers **HTTP 201** with `status: INVALID` and a
list of `statuses` error rows. That response used to be stored as a dead
stored shipment with the raw JSON in the chatter.

Now `unifaun_raise_on_invalid()` raises a `UserError` **instead of storing
anything**, with the carrier name, a headline naming the actual problem,
and one row per error including the raw code and a translated explanation:

```
Unifaun could not book this shipment.

Carrier: PostNord - Brev

The Unifaun account has no customer number (agreement) for this carrier.
Add the customer number on the sender card in Unifaun Online, or order the
agreement from Unifaun/nShift support.

CustNoNotMandatory (Party_CustNo): The user has no customer number for this carrier.
    -> The Unifaun account has no customer number (agreement) ...
```

The message code map (`UNIFAUN_ACCOUNT_ERRORS`) covers
`NoLicenseForService`, `CustNoNotMandatory`, `NoRoute`, `Mandatory`,
`MaxPerimeter`, `MaxSumLengthWidthHeight`, `MaxCircumferencePlusLength`,
`MaximumFlt`, `MinimumWeightLimit`, `SmsOrEmailMandatory`,
`SelectSMSorEmail`, `Illegal`, `InvalidContentsForPartyField`,
`CanNotSendFromZipcode` and `InvalidZipCode`. An account-level code
(`NoLicenseForService` / `CustNoNotMandatory`) is promoted to the headline
because it explains the other rows. Unknown codes still produce a row with
the raw text.

### Tracking number

Some services (e.g. **P52**, pallet) return `shipmentNo: null` and put the
traceable number on the parcel instead (`parcels[].parcelNo`). The module
falls back to `parcelNo`, so `carrier_tracking_ref` is populated either way.

### Label PDFs

Labels are returned by `POST /stored-shipments/{id}/shipments` only when
the account holds the **APIConnect** function with the **REST API Print**
license key (Help → Session → License keys).

**The media format decides whether a document is produced at all.** With
the license in place, `laser-a4` still returns `pdfs: []` for a domestic
P52 shipment — it is the format used for waybills and customs documents,
not for labels. The thermal formats return exactly one label:

| `target1Media` | Result for P52 |
|---|---|
| `laser-a4` | `pdfs: []` (nothing to print for a domestic shipment) |
| `thermo-190` | 1 label PDF (`media: thermo-190`, `documentType: LABEL`) |
| `thermo-se` | 1 label PDF |

So a carrier whose print settings point at `laser-a4` looks broken even
when the license is correct: the shipment ends up `status: PRINTED` with an
empty `pdfs` array and no error is raised. Set `format_1` to a working
format on the carrier's print settings for label printing.

Measured against P17, P18 and P52 (all three behave identically):

| Format | PDF | Paper | Prints |
|---|---|---|---|
| `laser-a5` | 1 label | 148 x 210 mm (A5) | one A5 label |
| `laser-2a5` | 1 label | **210 x 297 mm (A4)** | two A5 labels on one A4 sheet |
| `laser-ste` | 1 label | **210 x 297 mm (A4)** | two STE labels (107x251) on one A4 sheet |
| `thermo-se` | 1 label | 107 x 251 mm | STE thermal label |
| `thermo-190` | 1 label | 107 x 190 mm | thermal label |
| `thermo-165` | 1 label | 107 x 165 mm | thermal label |
| `laser-a4` | **none** | — | waybill/customs only — nothing for a domestic parcel |
| `thermo-brev3` | **none** | — | 107 x 72 mm, letter services only |

There is no format that gives a single label on A4 paper for a domestic
parcel: the A4 formats put two labels on the sheet.

Print settings are editable from **Inventory -> Unifaun -> Unifaun Print
Settings** (list and form, with a warning about the two dead formats). A
carrier needs `unifaun_print_settings_id` set before Confirm Transport —
otherwise it raises "No print settings found for carrier X".


When `pdfs` is non-empty, each entry carries an `href`; the module
downloads it with the same Basic auth and stores it as an
`ir.attachment` plus a `stock.picking.unifaun.pdf` row. The documents are
only available for **1 hour** after the shipment is created.

### Track & trace URL

The URL is built from `unifaun_shipmentid` / `unifaun.order.shipmentid`. It
contains the API key as a query parameter (Unifaun's own contract) — do not
log it.

## Webhooks (Order Management API)

Push notifications from Unifaun/nShift live in the **Order Management API**
(`https://oms.unifaun.com/api`) — *not* in the Shipment API
(`https://api.unifaun.com/rs-extapi/v1`).

### Authentication

The OMS API does not take Basic auth. The same API-key pair is exchanged for a
JWT:

    GET https://api.unifaun.com/rs-extapi/v1/sessions/jwt   (HTTP Basic)

The token is valid 12 h and is sent as `Authorization: Bearer <jwt>`. The
module caches it in process (keyed on db, company and a fingerprint of the
API-key) for 11 h and retries exactly once on a 401. The token is never
written to the database and never logged.

### One webhook per subject

`POST /webhooks` takes a **single** `subject` — an enum out of
`ORDER_CREATED`, `ORDER_UPDATED`, `ORDER_DELETED`, `SHIPMENT_CREATED`. Sending
a list answers `400 The JSON value could not be converted to
Oms.Common.Models.Enums.WebhookSubject`. Each webhook also gets its **own**
`signingSecret` (`whsec_...`), different from the others.

Four subjects therefore mean **four webhooks, four ids and four secrets**. The
module stores them as `unifaun.webhook` rows (one per subject) under a
per-company `unifaun.webhook.config` (`token`, `order_channel_ids`,
`subjects`).

`POST /webhooks` without `orderChannelIds` answers
`500 Webhook requires at least one order channel`. The Create button resolves
the channel for you: it prefers the channel named **"Odoo"**, otherwise the
first enabled channel with `integration == 'custom'`. If the account has none,
create one in Unifaun (*Order management → Order channels → Create order
channel → Custom integration*).

### The endpoint

    POST /unifaun/webhook/<company_id>/<token>

- `type='http'` (not `json`): the HMAC covers the **raw** request body, so the
  body is read before any parsing.
- Unknown company/token → **404** (a secret is not even looked at).
- No configured secret, or a signature matching none of the active secrets →
  **401**, so the failure shows up in Unifaun's delivery log instead of looking
  like a success.
- Valid signature → **200** `{"received": true}`, also for test events,
  unmatched pickings and unknown subjects. Anything else makes Unifaun retry,
  and a retry cannot succeed for those cases.
- Duplicate `event_id` → absorbed by the unique constraint inside a savepoint;
  one row, no side effects.

### Signature verification

    X-Nshift-Signature-256: sha256=<hex>
    X-Nshift-Timestamp: <unix seconds>

    HMAC-SHA256(key = signingSecret (the whole "whsec_..." string),
                msg = timestamp + "." + raw_body)

Verified live against a real Unifaun test event. Because the payload `subject`
cannot be trusted before the signature is checked and every webhook has its own
secret, the endpoint tries **all** active secrets for the company
(`unifaun.webhook.config._get_all_secrets()`) and accepts on the first
`hmac.compare_digest` hit.

Old timestamps are logged but never rejected: Unifaun retries for hours, and a
replay is harmless because `event_id` is unique.

### Secret storage

Resolution order for a secret:

1. keykeep (purpose `unifaun_webhook_secret`),
2. `res.company.unifaun_webhook_secret` (`groups='base.group_system'`),
3. `None`.

Each webhook's own `signing_secret` lives on `unifaun.webhook` with
`groups='base.group_system'`. Deliberately **no** `ir.config_parameter`
fallback — the webhook is new, so there is no legacy row to keep working.

### Event handling

| Subject | Status | Effect |
|---|---|---|
| `SHIPMENT_CREATED` | `test` | `data.test` is true — stored, no picking touched |
| `SHIPMENT_CREATED` | `processed` | `data.orderNo` matched a `stock.picking.name` (fallback: `unifaun.order.name`) → `carrier_tracking_ref` set, `unifaun_id.shipmentid` synced |
| `SHIPMENT_CREATED` | `unmatched` | no match — stored + warning, still HTTP 200 |
| `ORDER_CREATED` / `ORDER_UPDATED` / `ORDER_DELETED` | `processed` | recorded, no picking touched |
| anything else | `unknown` | recorded, still HTTP 200 |

Tracking number: `data.shipmentNo`, falling back to the parcels' `parcelNo`
(P52 and other pallet services leave `shipmentNo` null).

`ORDER_*` subjects only fire once the Order API (`/orders`) is actually used —
the account has 0 orders today, so those webhooks are created for the day it
is. Events are listed under **Inventory → Unifaun → Webhook Events**.

### Webhooks do not carry labels

A webhook never contains a PDF. Labels still require the paid **APIConnect**
function with the **REST API Print** license key (see *Label PDFs* above).

### Test mode (redirect notifications)

A booking against a live Unifaun account creates a **real** shipment and
several PostNord services send a **real** SMS/e-mail to the recipient at
that moment — before Confirm Transport. A made-up phone number in a probe
turned out to belong to a real person who then received a stream of
notifications (incident 2026-12-30).

With **Settings → Unifaun → Test mode** on, `unifaun_apply_test_mode()`
replaces the recipient's `phone`, `mobile`, `sms` and `email` with
`unifaun.test_phone` / `unifaun.test_email` (stored in
`ir.config_parameter`). The booking is still real; only the notifications
go to the test recipient. Name and address are never touched.

There is no sandbox on the Unifaun account and stage shares the production
API key, so this is the guard. Always clear the test contact after testing.
