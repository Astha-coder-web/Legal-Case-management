# LegalSmart

LegalSmart is a React/Vite frontend with a FastAPI authentication API backed by MongoDB.

## Local setup

Requirements: Node.js 22.12+ (or 20.19+), Python 3.11+, and a reachable MongoDB instance (local MongoDB or MongoDB Atlas).

1. Create a Python environment and install the backend dependencies from the repository root:

   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
   ```

   On macOS or Linux, use `python3.11 -m venv .venv` and `./.venv/bin/python -m pip install -r backend/requirements-dev.txt`.

2. Configure the API environment:

   ```powershell
   Copy-Item backend\.env.example backend\.env
   ```

   Edit `backend\.env` and set `MONGODB_URI` to your MongoDB connection string. Set `MONGODB_DATABASE=LegalCases` for accounts, cases, clients, and payments, and `MONGODB_REMINDERS_DATABASE=AllRemainders` for the pending notification queue. Generate a private `JWT_SECRET` of at least 32 characters; for example, run `py -c "import secrets; print(secrets.token_urlsafe(48))"` and paste the result into `backend\.env`. The example keeps this value blank so the API cannot start with a known placeholder secret.

   LegalSmart adds source-linked `knowledge_terms`, `knowledge_lessons`, `knowledge_bookmarks`, `knowledge_progress`, and `knowledge_usage` collections to `LegalCases`. Startup creates indexes and seeds only missing curated terms and lessons; it does not overwrite existing records or remove any database data. Set `LIBRETRANSLATE_URL` to the private LibreTranslate service address (the local default is `http://localhost:5000`). `LIBRETRANSLATE_API_KEY` is optional and should be set only if that service requires a key. `GOOGLE_TRANSLATE_API_KEY` is not used by PDF translation; it remains available only for the separate legacy knowledge dictionary fallback.

3. Install the locked frontend dependencies and start the app from the project root:

   ```powershell
   npm ci
   npm run dev
   ```

   The launcher uses the repository's `.venv` when available, then a system Python fallback. It starts FastAPI on port 8000 and Vite on port 5173; Vite proxies `/api` to FastAPI. If LibreTranslate is installed in `.venv` or is already running on port 5000, the launcher also starts or reuses it. Translation features need a configured LibreTranslate service; the rest of the app can run without it. Press Ctrl+C to stop services started by this command. If a port is already serving the expected LegalSmart service, the launcher reuses it; if another process owns a required port, startup reports the service, port, and process ID. Set `LEGALSMART_PYTHON` or `LEGALSMART_LIBRETRANSLATE_EXECUTABLE` to use a specific executable.

   If frontend Firebase or Razorpay checkout is enabled locally, copy `.env.example` to `.env` and fill only the public `VITE_*` values. Leave `VITE_API_BASE_URL` blank so the Vite proxy is used.

   In PowerShell installations where the execution policy blocks `npm.ps1`, use `npm.cmd ci` and `npm.cmd run dev`.

## Deployment: Vercel and Render

The repository includes `vercel.json` for the Vite build and React Router deep links, plus `render.yaml` for the FastAPI service. Deploy from the repository root. Vercel builds with `npm run build` and serves `dist`; Render installs `backend/requirements.txt`, runs Uvicorn on the platform-provided `$PORT`, and checks `/api/health`.

1. Create the Render Blueprint from `render.yaml`. In the Render environment settings, provide the MongoDB Atlas URI, the exact frontend origin, and the public frontend/backend URLs. Keep `MONGODB_DATABASE=LegalCases` and `MONGODB_REMINDERS_DATABASE=AllRemainders`. The blueprint generates a private JWT secret. In MongoDB Atlas, allow the Render service to connect and grant its database user access only to the required database.
2. Add a custom domain to each service under the same parent domain, such as `app.example.com` for Vercel and `api.example.com` for Render. The API uses secure, host-only `SameSite=Lax` session cookies, so the default `vercel.app` and `onrender.com` domains are cross-site and will not share browser sessions reliably. Set Render `FRONTEND_ORIGINS` to the exact Vercel custom origin (for example `https://app.example.com`), `FRONTEND_URL` and `PUBLIC_APP_URL` to that frontend URL, and `BACKEND_URL` to the API URL. Set `AUTH_COOKIE_SECURE=true`.
3. In Vercel, import the repository with the project root as the root directory. Set `VITE_API_BASE_URL` to the Render API custom URL, such as `https://api.example.com`, and add the public frontend `VITE_FIREBASE_*`, `VITE_RAZORPAY_KEY_ID` values if those features are enabled. These variables are embedded at build time; redeploy after changing them. Keep all server-side secrets out of Vercel `VITE_*` variables.
4. Configure integrations only when their credentials and services are ready:
   - MongoDB Atlas: set `MONGODB_URI` in Render and allow the Render service's outbound connection.
   - Razorpay: start with test credentials, set `RAZORPAY_ENVIRONMENT=test` and `RAZORPAY_MODE=test`, and configure the Razorpay webhook URL as `https://api.example.com/api/payments/webhooks/razorpay`. Switch to live credentials only after end-to-end test payments and webhook signature verification succeed. Set `RAZORPAYX_CREDENTIAL_ENCRYPTION_KEY` to a generated Fernet key before enabling stored payout accounts.
   - Firebase: add the Web app's public values to Vercel. Upload the Admin service-account JSON in Render **Environment → Secret Files** as `firebase-service-account.json`, then set `FIREBASE_SERVICE_ACCOUNT_FILE=/etc/secrets/firebase-service-account.json` and `FIREBASE_PROJECT_ID` in Render. The push worker needs a continuously running API process.
   - LibreTranslate: deploy it as a private service, then set `LIBRETRANSLATE_URL` and optional `LIBRETRANSLATE_API_KEY` in Render. Do not expose this service publicly without access controls.
5. The FastAPI app runs the case-reminder scheduler inside its API process and uses MongoDB leases to coordinate instances. Keep the Render API on an always-on plan for reminder delivery. Indian Laws uses on-demand Wikipedia search and does not require a separate legislation import worker.

Before using the deployed site, verify `/api/health`, sign-up/login, profile and team permissions, case creation (including court name), and a test-mode payment/webhook. The code and deployment templates are prepared, but production integrations still require your own service accounts, domains, and credentials.

## LibreTranslate text and PDF translation

Short-text translation is available through the authenticated FastAPI endpoint `POST /api/translate`. FastAPI sends form-encoded requests to LibreTranslate; the browser never receives the service URL or API key. Text is limited to 1,000 characters, rate-limited to 20 requests per user per minute (with a shared service limit), and is not written to MongoDB. Users must confirm that submitted text contains no confidential, privileged, or personal case information.

When the local LibreTranslate executable is installed or configured, `npm run dev` starts it with `--load-only en,hi` and `LT_DISABLE_FILES_TRANSLATION=false`, and waits for both English↔Hindi directions. Otherwise, configure a reachable private LibreTranslate service in `backend\.env`; translation routes stay unavailable until that service is reachable.

Both English→Hindi and Hindi→English models must be installed. `--load-only en,hi` loads the two language codes and their available translation pairs. LegalSmart checks LibreTranslate's `/languages` response and only enables PDF translation when both directions are present. LibreTranslate's file translation endpoint is disabled only when the service is started with `--disable-files-translation` or `LT_DISABLE_FILES_TRANSLATION=true`; leave that flag off, or explicitly set `LT_DISABLE_FILES_TRANSLATION=false`. The app confirms the endpoint itself when the first PDF is submitted and reports a configuration error if it is disabled.

Set `LIBRETRANSLATE_URL=http://localhost:5000` in `backend\.env` and restart FastAPI. Leave `LIBRETRANSLATE_API_KEY` empty for an unkeyed local service; if LibreTranslate has API keys enabled, put the server-side key in `backend\.env` and restart FastAPI. Never put that key in a frontend `.env` file. `GET /api/translator/languages` checks that the `en` language exposes `hi` as a target and vice versa.

The document page sends the PDF from the browser to the session-authenticated FastAPI endpoint, which forwards it to LibreTranslate's `POST /translate_file`. FastAPI validates the service's `translatedFileUrl`, fetches the file itself from the configured service origin, and exposes only LegalSmart's authenticated job and download routes to the browser. Requests are limited to 15 MB, 150 pages, and 300,000 extracted characters. PDF uploads are limited to 3 translations per user and 12 across the service per minute, with the existing active and retained job caps. The app does not write source PDFs or translated PDFs to its filesystem or MongoDB. Its reader text and translated PDF remain in process memory for up to one hour and disappear if the API restarts. LibreTranslate manages its own temporary files; keep that service private and use its configured file cleanup.

To verify the service directly with a non-confidential searchable sample PDF, run:

```powershell
curl.exe -F "file=@sample.pdf;type=application/pdf" -F "source=auto" -F "target=hi" http://127.0.0.1:5000/translate_file
```

For an end-to-end test, log in to LegalSmart, open **Translate legal documents**, upload a searchable PDF under the configured limits, choose Auto detect or English/Hindi and the other language as target, check the authorization box, and select **Translate PDF**. The page reader and download should both show the LibreTranslate result. Use non-confidential material for testing.

This repository does not include a Dockerfile or Docker Compose setup. In a deployment where FastAPI and LibreTranslate run as containers on the same Compose network, set `LIBRETRANSLATE_URL=http://libretranslate:5000` (using the Compose service name); `localhost` inside the FastAPI container points back to FastAPI itself. Keep LibreTranslate on a private network and do not publish it as an unrestricted public service. The browser calls only LegalSmart's cookie-session authenticated, rate-limited endpoint.

## Authentication

- `POST /api/auth/signup` stores a normalized email, display name, and Argon2 password hash in the `users` collection in the `LegalCases` database. Plain-text passwords are never stored.
- `POST /api/auth/login` verifies the Argon2 password hash and creates a random session ID plus secret. The `HttpOnly` cookie contains both; MongoDB stores only the one-way secret hash, CSRF-token hash, user ID, device label, expiry and revocation state. No bearer token is stored in browser storage.
- `GET /api/auth/me` validates the server-side session on every request, checks both inactivity and absolute expiry, reloads the user and role from MongoDB, and provides a session-bound CSRF token in the `X-CSRF-Token` response header.
- Unchecked **Remember me** uses a browser-session cookie with a 30-minute inactivity limit and 12-hour maximum lifetime. Remembered sessions persist for up to 30 days, expire after 7 days of inactivity, and refresh their inactivity deadline when used. MongoDB TTL cleanup removes records after their absolute expiry.
- Every mutating API request requires an exact configured `Origin` or `Referer`; authenticated requests also require the matching `X-CSRF-Token`. CORS allows credentials only for the exact origins in `FRONTEND_ORIGINS`.
- Login attempts are capped at 20 per email in a 15-minute window. Five incorrect passwords in that period temporarily lock that account for 15 minutes. Passwords are never stored in plain text.
- `POST /api/auth/logout` revokes the current session. `POST /api/auth/logout-all` revokes every session for the account. `GET /api/auth/sessions` lists active devices, and `DELETE /api/auth/sessions/{session_id}` signs one out. `POST /api/auth/password` changes the password and revokes all existing sessions.
- The dashboard's **Security settings** page lists active sessions, signs out other devices or all devices, and changes the password.
- Cases, clients, and payment-ledger entries are saved in user-scoped collections in `LegalCases`. Cases include an optional case number, case type, court, status, and hearing date. The overview calendar colors active upcoming cases green, missed unresolved hearings red, and pending or closed matters yellow; selecting a case opens its details. Future hearings on non-closed cases are queued in `AllRemainders.reminders` with the case and client names, user identity, notes, UTC hearing timestamp, local date/time/weekday, and timezone. APScheduler marks them due every five seconds; the dashboard removes each queue entry after delivering its browser notification. Keep the dashboard open to receive them. The browser Notifications API cannot deliver while the site is closed; background delivery requires a push service.
- Users can edit or delete their own cases. Case images are streamed in chunks to the `case_attachments` GridFS bucket in `LegalCases` and are removed when the case is deleted. There is no application-level image size limit; actual uploads are limited by available storage and any MongoDB, network, or hosting limits.
- Each account receives a one-time lifetime allowance of five new case saves by default. Existing cases are grandfathered. A saved-case usage ledger and idempotency keys protect quota accounting; edits, reads, deletes, retries, and failed saves do not consume another save.
- After the five free case saves, new cases are held as private pending requests until the ₹599/month LegalSmart Unlimited subscription is confirmed active by Razorpay. The plan allows unlimited case creation while its paid period is active; professional fees lawyers collect from clients remain in the existing invoice and transaction ledger.

### Case creation billing

LegalSmart Unlimited costs ₹599 per month and includes unlimited case creation while the subscription is active. Case billing reuses the backend Razorpay integration's `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`, and `RAZORPAY_MODE`; optional `CASE_CREATION_RAZORPAY_*` values override them when subscriptions use a separate platform account. Razorpay settings may also be placed in `backend\razorpay.env`; only `RAZORPAY_*`, `CASE_CREATION_RAZORPAY_*`, and `PAYMENT_*` entries are read from that file, and non-empty environment or `backend\.env` values take precedence. The monthly Razorpay Plan is created once and its ID is stored in MongoDB; `CASE_SUBSCRIPTION_PLAN_ID` can be set to use a Plan created in the Razorpay Dashboard instead. Start with test credentials and an `rzp_test_` key. Register `/api/billing/razorpay/webhook` in Razorpay Test Mode for `subscription.authenticated`, `subscription.activated`, `subscription.charged`, `subscription.pending`, `subscription.halted`, `subscription.cancelled`, `subscription.paused`, `subscription.resumed`, and `subscription.completed` events, using the configured webhook secret. Razorpay subscriptions are limited to 120 monthly billing cycles, after which the customer can subscribe again.

The browser callback does not grant access by itself. FastAPI validates Razorpay's subscription signature and confirms the subscription, plan, payment state, and paid period directly with Razorpay; the webhook independently verifies HMAC-SHA256 over the raw request body and deduplicates event IDs. Subscription payments, pending cases, and receipts are kept outside the professional-fee ledger. Failed, pending, expired, or unauthenticated subscriptions do not unlock cases. Customers can cancel renewal from Platform billing and retain access through the current paid period. Receipts identify this as a LegalSmart platform service receipt and are not tax invoices.

## Mobile and browser push notifications

LegalSmart uses Firebase Cloud Messaging (FCM) Web Push for the existing case-hearing reminder flow. It does not currently have standalone meeting or task reminders; only future hearings on non-closed cases are scheduled. Reminder timestamps are stored in UTC, and the FastAPI scheduler checks due reminders every five seconds. The reminder queue is persisted in the existing `AllRemainders.reminders` collection, so reminders survive API restarts. MongoDB leases coordinate concurrent API instances, notification records and delivered-device IDs prevent ordinary duplicate sends, and temporary delivery failures are retried up to five times. A process crash after FCM accepts a message but before MongoDB records the result can still result in a duplicate; FCM does not provide an exactly-once transaction with MongoDB.

### Firebase Console setup

1. Create or select a Firebase project at [Firebase Console](https://console.firebase.google.com/) and add a **Web app**. Copy its web-app configuration values from **Project settings → General → Your apps**.
2. In **Project settings → Cloud Messaging → Web Push certificates**, generate or copy the VAPID key pair's **Key pair** public key. Configure that public key as `VITE_FIREBASE_VAPID_KEY`; do not put the private key in the frontend.
3. Ensure the Firebase Cloud Messaging API is enabled for the project.
4. Create backend credentials. In **Project settings → Service accounts**, generate a private key for the Firebase Admin SDK (or provision a restricted service account with Firebase Admin SDK permissions in Google Cloud). Store the downloaded JSON outside the repository in a protected secrets directory. Restrict its file permissions to the backend service account; never commit it, serve it from the frontend, or paste it into chat.
5. Add the following values to the frontend `.env` (the web-app configuration and VAPID public key are public client configuration):

   ```dotenv
   VITE_FIREBASE_API_KEY=<Firebase Web app apiKey>
   VITE_FIREBASE_AUTH_DOMAIN=<Firebase Web app authDomain>
   VITE_FIREBASE_PROJECT_ID=<Firebase project ID>
   VITE_FIREBASE_STORAGE_BUCKET=<Firebase Web app storageBucket>
   VITE_FIREBASE_MESSAGING_SENDER_ID=<Firebase Web app messagingSenderId>
   VITE_FIREBASE_APP_ID=<Firebase Web app appId>
   VITE_FIREBASE_VAPID_KEY=<FCM Web Push public VAPID key>
   ```

6. Add these server-only values to `backend\.env` (or your hosting provider's secret manager), using the actual project ID and absolute service-account JSON path:

   ```dotenv
   FIREBASE_SERVICE_ACCOUNT_FILE=C:\path\outside\the\repository\firebase-service-account.json
   FIREBASE_PROJECT_ID=<Firebase project ID>
   ```

   Protect the service-account JSON and `backend\.env` with operating-system or hosting-provider access controls. Restart FastAPI after changing backend settings and rebuild/restart the frontend after changing `VITE_*` values. Until valid values are supplied, the API continues to work but push delivery remains disabled.

### Hosting and device requirements

- Serve LegalSmart over HTTPS in production; localhost is supported for local development. Deploy `public\firebase-messaging-sw.js` at the site root so it is reachable as `https://<your-domain>/firebase-messaging-sw.js`. Keep it at the root: its root scope is required for closed-tab notifications.
- The backend must be a continuously running FastAPI service with network access to MongoDB Atlas and Firebase. Its in-process APScheduler triggers delivery; for multiple API instances, all instances must use the same MongoDB database so reminder leases coordinate them. Configure your platform to restart the API on failure.
- Android requires a compatible browser (for example, current Chrome), HTTPS, browser notification permission, and a registered device. iOS/iPadOS Web Push requires a supported release (iOS/iPadOS 16.4 or newer), Safari, HTTPS, and LegalSmart added to the Home Screen and opened as an installed web app. Not all browsers/devices support Web Push.
- Notification permission is requested only after the user selects **Enable push on this device** in **Settings → Notifications**. If permission was denied, change it in the browser or device settings; LegalSmart will not repeatedly prompt. Choose **Private** lock-screen previews to avoid showing case names. Push is disabled by default.
- Device tokens and notification records are stored in `LegalCases.device_tokens` and `LegalCases.notifications`, respectively. Authenticated APIs restrict devices and records to their owner; Firebase tokens and service credentials are never returned by the API or logged. Startup creates the needed indexes without deleting existing reminder or user data.

### Verify push delivery

1. Start FastAPI and the frontend with the configured environment values; check that Settings → Notifications shows **Firebase ready**.
2. On a supported device, sign in, open **Settings → Notifications**, select **Enable push on this device**, and grant the browser permission. Select **Send test notification** to verify Firebase delivery without waiting for a reminder.
3. Create or edit a case with a future hearing time. Ensure **Push hearing reminders** is enabled in notification preferences. Close the site tab and wait until the hearing time; the backend scheduler should deliver the private-by-default reminder independently of the browser page.
4. Select the delivered notification. LegalSmart opens the authenticated case route and loads the case through the normal owner-scoped API; notification payloads do not contain case details. Test separately on Android and an installed iOS web app if both platforms are required.

## Payment Records

- Payment Records is a profile-scoped diary for lawyers to manually record payments made or received outside LegalSmart. Saving a record does not initiate, detect, track, or verify a financial transaction.
- Authorized profile members can search and manage payment records according to the profile's payment permission. Case-level payment permissions remain independent from case access.
- Invoices are saved as structured records and rendered as PDFs when requested; generated PDFs are not stored in MongoDB. Creating an invoice does not create a payment record.
- Razorpay remains configured for LegalSmart's own subscription billing and verification. It is not used to process lawyer-client payments recorded in this section.

## Legal Knowledge Hub

- The authenticated hub includes the source-linked English/Hindi Dictionary, a real-time Indian Laws search, Live Court Boards, and private saved words and learning progress. Dictionary definitions and the existing learning data remain in MongoDB; Indian Laws does not store full article content.
- Indian Laws searches the English Wikipedia MediaWiki API on demand. It shows encyclopedia summaries, article headings, available topics, source/revision links and an India Code search/reference when available. Wikipedia coverage can be incomplete or outdated; it is not official statutory text and is not guaranteed to include every Central or State law. Users should verify current wording and commencement with [India Code](https://indiacode.gov.in/) or the [eGazette of India](https://egazette.gov.in/).
- Private saved-law records contain only the Wikipedia page ID, title, reference URL, saved date and reading progress. They do not duplicate article text. No law-content response is retained by LegalSmart.

### Dictionary search sources

- The existing Dictionary page now supports words, multi-word phrases, Latin terms, section references, and Hindi Unicode input through the authenticated `/api/dictionary/search` route. The original single-word `/api/dictionary/english/{word}` route remains available for older clients. Search queries are rate limited; licensed/reference-safe results are cached by a SHA-256 key with TTL expiration, while Free Dictionary entries are fetched on each search and not retained in the new search cache. Browser recent-search history stays in local storage.
- Free Dictionary is queried for single English words. Wiktionary uses its MediaWiki API to resolve canonical pages and redirects, then its structured definition endpoint. Wikipedia Action API results are ranked by title relevance and are labelled as encyclopedia summaries, not definitions or legal authority. Wikimedia text is attributed and linked under CC BY-SA.
- Cornell Wex and India Code are reference-link integrations only. LegalSmart does not scrape Cornell Wex or copy its text; its terms describe LII-created content as copyrighted and limit use. India Code is linked as the official Indian statutory source; LegalSmart does not claim to call a public India Code API.
- No API keys are required for public dictionary sources. Set `WIKIMEDIA_USER_AGENT` in `backend/.env` to include the real deployed site URL or a monitored email; a valid `PUBLIC_APP_URL` also supplies the contact URL. Wikimedia calls are skipped when neither is configured, rather than sending an unidentified client. Dictionary caches expire within 24 hours and are capped at 200 entries per cache collection and 32 KiB per cached record. Empty/error responses are not cached, and Free Dictionary entries are fetched on each search because they are not retained. Hindi/English machine translation uses the existing private LibreTranslate service and is optional; its translated output is clearly labelled and is not a verified legal translation. No translation request is sent until the user selects the translation action.
- To verify the UI, open Dictionary, search a phrase such as `Habeas Corpus` or `Section 138 Negotiable Instruments Act`, choose a category and jurisdiction, and submit with Enter. Check the source links and status disclosures. Providers can return partial results during outages; Cornell Wex and India Code reference links remain available without an API call.

### Indian Laws and legal-source limits

The old Open India Law dataset importer, MongoDB legislation collections, automatic sync worker and local amendment-publication workflow have been retired. LegalSmart no longer downloads or imports a full legislation corpus. Wikipedia is queried when a user searches; article details are fetched when opened. Responses are marked `private, no-store`, and only a user's small saved reference and reading progress are persisted. The law collection backup and removal are handled separately from ordinary application startup.

The admin **Legal data review** route now explains this source limitation instead of offering the retired publication workflow. LegalSmart does not determine whether an Act or amendment is currently in force. Follow official sources for authoritative law.
- **Translate Legal Documents** uses LibreTranslate's file endpoint, not Google. It supports English→Hindi, Hindi→English, and automatic source detection. It keeps original and translated page text plus LibreTranslate's translated PDF in temporary process memory. Reader and download use the same result. Each job is limited to 15 MB, 150 pages, and 300,000 extracted characters. Results expire after one hour and are lost if the API process restarts; this in-memory job store requires a single API process and is not a durable queue. FastAPI does not persist uploads or translated files. It closes the multipart upload and clears its source bytes after processing. PDFs should contain searchable text; OCR can help the local reader but LibreTranslate must also be able to extract text from the uploaded PDF.
- Uploader consent is required before the PDF is sent to the configured self-hosted LibreTranslate service. LibreTranslate stores temporary files as part of file translation; its API does not expose a delete operation, so the service's temporary-file cleanup scheduler must remain active. Keep the service private. See the official [LibreTranslate file API](https://docs.libretranslate.com/api/operations/translate_file/) and [installation options](https://docs.libretranslate.com/guides/installation/) for service configuration. The separate knowledge dictionary fallback may still use `GOOGLE_TRANSLATE_API_KEY`; that key is not required for PDF translation.
- Machine output is unofficial and not certified or legal advice. Complex tables, columns, handwriting, and scanned images may not translate accurately. Never upload confidential, privileged, or personal case information unless you are authorized to share it with your configured translation service.
- Indian Kanoon was evaluated but is not enabled: its API requires authorization, has prepaid usage, and specifies prominent attribution. Review its [API documentation](https://api.indiankanoon.org/documentation/), [pricing](https://api.indiankanoon.org/pricing/), and [terms](https://api.indiankanoon.org/terms/) before adding it. An AI legal explainer is also not enabled; the hub works without an AI provider or key.
- Educational explanations and translations are not legal advice or certified translations. Follow each linked statute or judgment for the authoritative material.

For local HTTP development, `AUTH_COOKIE_SECURE=false` keeps the session cookie usable on localhost. In production, terminate TLS before the API, set `AUTH_COOKIE_SECURE=true`, and configure `FRONTEND_ORIGINS` with exact HTTPS origins (no wildcard). Session cookies are `HttpOnly`, `SameSite=Lax`, and host-only. Keep the frontend and API on the same site so browser SameSite cookie rules allow credentialed requests.

## Checks

```powershell
npm run build
npm run lint
```

Install Python development requirements first, then run the backend suite from the repository root:

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests
```

On macOS or Linux, run `./.venv/bin/python -m pytest backend/tests`.

Backend tests use an in-memory MongoDB substitute and do not require a running database.
