# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- `sales_from_transactions` (off by default): `sale` events come from Edge's transaction lines when they have the sale. This adds sales the item files missed and corrects totals, under the same `sale_key`.
- `special_orders_placed_since` (empty by default): with `sales_from_transactions` on, special order pickups for orders placed before that day are not sent.
- `resend-sales --since YYYY-MM-DD [--yes]`: once, after switching `sales_from_transactions` on, sends the sales already stored that are new or changed. It reaches back to the start of `--since`, never before, counts sales kept as is and special order pickups by why they are left out, and never changes the customer on a sale already sent.
- A sale already sent is never sent again in a form that loses a piece's SKU, product detail or tax, and only when something meaningful changed. Its type changes only when the item files say a layaway opened or closed. See [configuration](docs/configuration.md#sales-from-transactions).
- The special order date is the order's own sale number (`ReferenceNo` / `ItemSpecialOrderKey`), not when the piece arrived. A pickup with no order date is left out.

- Keeping less customer data. New `minimise` setting, off by default. When on, a customer is stored without street, city, dates or notes, Edge's customer files are deleted as soon as they are read, and once a destination has acknowledged a customer the email, phone and last name are kept only as SHA-256 hashes next to the first name, last initial, province or state, country and postal code. A later sale for that customer goes out with the customer key and the hashes, marked `minimal`. `edt_bridge.py minimise` applies the setting once to customers already stored; without `--yes` it only counts. See [configuration](docs/configuration.md#keeping-less-customer-data).
- The bridge records when a destination first acknowledged a customer's details (`customers.sent_at`). This happens with `minimise` off too, and changes nothing else.
- `encrypt` now checks every table in the encrypted copy against the original, including transactions.
- CI runs the tests a second time with the optional encryption package installed.

- Transactions. The bridge now reads the `*Transaction.json` files Edge Data Transfer sends when Upload Transactions is on, full and incremental: every line of every sale, including returns, voids, layaway and special order pickups, repairs, gift certificates, trade-ins, shipping and other charges, with the staff member who rang it up. A sale's lines in a new file replace the stored ones. Transactions are stored only: they send nothing to destinations, which still hear about sales from the item files.
- Each transaction line is matched to the piece the bridge holds, so reports can show its brand and category.
- Web interface: a Reports page with net sales, number of sales, average sale, pieces sold and returns for any date range and store, compared with the year before; a chart of net sales by day or month; and tables by store, staff, brand and category, top sellers, and services. The Sales page lists every transaction with its lines. Customer and piece pages show their transactions, and customer totals come from them.
- Data API: `/v1/transactions`, `/v1/transactions/{sale_key}` and `/v1/reports/sales`, under the `sales` scope. Staff are given by number, not name.
- New `store_names` setting for the Reports and Sales pages.

- A sale now carries each piece in full, not only its key and name: sale price, tax, retail price, discount, vendor style code, style, barcode, stock number, metal, size, length, image and store. This applies to `sale` events and to `/v1/sales`. Sales already stored get the new details once on the first run, keep their own lines and totals, and are not sent to destinations again.
- Web interface: the inventory can be listed by SKU or by piece. A piece opens to its own page with every field Edge holds on it and its sale. A SKU opens to a page showing what all its pieces share and which fields differ between them.
- Optional database encryption. Set `db_key_env` and the database file is AES-256 encrypted with SQLCipher (`pip install sqlcipher3-binary`, the one optional package). `encrypt` converts an existing database. The bridge refuses to start unencrypted when a key is configured.

### Security

- A file the bridge cannot read (wrong shape, text where a number belongs, nesting too deep) is moved to `failed/` and nothing from it is kept. Before, one such file stopped every file after it on every pass.
- Links in the inbox are never followed. A linked `*ItemList.json` or `*CustomerList.json` is removed unread, and `completed/` or `failed/` are replaced if they are links. Before, the account that uploads could point `completed/` at another folder and have old `.json` files there deleted.
- A destination that hangs up while sending an error no longer stops the pass.
- With Cloudflare Access set for the interface, every request needs the Access token, including one made on the server itself.
- Processed files kept in `completed/` and `failed/` no longer hold social security numbers.
- New `archive_dir` setting: keep `completed/` and `failed/` outside the upload folder.
- Inbox files are opened without following links. A file over `max_file_mb` (default 500) goes to `failed/` unread.
- Destinations must use `https://`. Plain `http://` is allowed only to this machine.
- A refused delivery logs only its status, not the reply. Delivered events are removed from the outbox after the retention period.

## [0.1.0] - 2026-11-10

First release.

### Added

- One-file, standard-library-only program for Python 3.9 and newer.
- Intake: watches a folder for the `*ItemList.json` and `*CustomerList.json` files that Edge Data Transfer uploads, full or incremental. It waits for a file to settle, skips content it has already seen and moves bad files to `failed/`.
- A SQLite database of pieces, customers and sales, with a change history, and ready-made views (`pieces`, `skus`, `unreferenced`, `sale_lines`, `customer_list`).
- SKU grouping from a configurable list of Edge fields, with a `fields` command to choose one and automatic regrouping when the list changes.
- Four event types (`sale`, `stock`, `item`, `customer`) delivered to destinations with retries and backoff.
- Destinations: a webhook, or a plugin file with its own `send` function.
- A web interface for inventory, sales, customers and settings.
- A Settings page for time zone, currency, SKU fields, retention, phone country code, API defaults and gold rules. Folders, destinations, secrets and Cloudflare settings stay server-only.
- A read-only data API under `/v1`: inventory by SKU or by piece, sales, customers, feed issues, `ping`, and a `GET /v1` description of itself.
- Three data layers: bronze (what Edge sent), silver (cleaned and checked, the default) and gold (silver plus your own rules).
- `updated_since` and cursor paging for keeping another system in step.
- Security: loopback-only listeners, Cloudflare Access token verified by the bridge, hashed API keys with scopes, optional expiry and revocation, rate limits, lockout after repeated bad keys, GET only, a read-only database connection and an audit log.
- Privacy: customer social security numbers are dropped on read. Config, database and logs are created readable only by their owner. Processed files are deleted after `retention_days`.
- Other files Edge sends, such as item photos, are removed from the inbox once they pass the retention period.
- Commands: `init`, `run`, `watch`, `status`, `retry`, `fields`, `show`, `serve`, `api` and `apikey`.
- 129 tests, a secret scanner and a CI workflow that runs both on Python 3.9 and 3.12.
- Documentation: setup, configuration, API, operations, security and contributing guides, with example systemd, sshd and Cloudflare Tunnel files.
