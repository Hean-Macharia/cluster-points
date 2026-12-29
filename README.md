# KUCCPS Cluster Points Calculator

Flask application for estimating KCSE cluster points from the shared 18-cluster subject rules in `kuccps_clusters.py`. The estimate uses the entered grade points and the best-seven aggregate. KUCCPS uses KNEC performance indices, which are not public, so results are estimates and the guide pages explain this limitation.

## Payment issue handling

- A reported M-Pesa receipt is matched against a uniquely recorded completed transaction, Paybill account number, and minimum payment amount. A matching transaction can activate the account automatically.
- A receipt not already recorded can be checked with Daraja Transaction Status. The query's asynchronous callback is authorized with an HMAC token derived from `SECRET_KEY`; receipt, account reference, result state, and `PAYMENT_AMOUNT` must all match before access is granted. Each verified issue grants one calculation, consumed atomically.
- Unmatched reports remain pending for admin review. The student can check status from the confirmation screen. The admin can review proof and approve or reject the report.
- No receipt is fabricated when a callback is missing metadata. Unmatched callback records are retried and retained for review.
- Failed payments remain visible in the admin dashboard; students retry only by starting another payment.
- Brevo email delivery uses `BREVO_API_KEY`, `BREVO_SENDER_NAME`, and `BREVO_SENDER_EMAIL`. Verify the sender address in Brevo. Calculation results and payment issue updates are emailed when these settings are present. SMTP remains an optional fallback using `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, and `SMTP_FROM`; use an app password where required. Defaults use STARTTLS on port 587; port 465 uses implicit TLS.

For Safaricom Transaction Status, configure `MPESA_TRANSACTION_STATUS_INITIATOR`, `MPESA_TRANSACTION_STATUS_SECURITY_CREDENTIAL`, `MPESA_TRANSACTION_STATUS_IDENTIFIER_TYPE`, `MPESA_TRANSACTION_STATUS_RESULTS_URL`, and `MPESA_TRANSACTION_STATUS_TIMEOUT_URL`. `MPESA_TRANSACTION_STATUS_PARTY_A` is optional and defaults to the business shortcode. Point the result URL to `/mpesa/transaction-status/result` and the timeout URL to `/mpesa/transaction-status/timeout` on the public Render service. The callback token is added by the app. Keep `SECRET_KEY` stable across Render instances and restarts. `PUBLIC_BASE_URL` sets canonical URLs, sitemap URLs, and calculator links in email; it defaults to `https://clusterpoints.studentsplacement.co.ke`.

`MPESA_PULL_NOMINATED_NUMBER` is not used by the receipt-based Transaction Status query. In a separate Pull Transactions integration, Courses Checker sends it as `NominatedNumber` during Pull registration; it is not the query's `PartyA`.

## Deployment

Install `requirements.txt` and run the app with Gunicorn, for example `gunicorn app:app`. Configure the existing MongoDB, Flask secret, and M-Pesa environment variables in the hosting service. Do not commit credentials or `.env` files.

The public sitemap is served at `/sitemap.xml`; search visibility depends on crawling, content quality, competition, and search engine decisions and cannot be guaranteed by the application.
