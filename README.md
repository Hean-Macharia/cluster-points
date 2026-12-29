# KUCCPS Cluster Points Calculator

Flask application for estimating KCSE cluster points from the shared 18-cluster subject rules in `kuccps_clusters.py`. The estimate uses the entered grade points and the best-seven aggregate. KUCCPS uses KNEC performance indices, which are not public, so results are estimates and the guide pages explain this limitation.

## Payment issue handling

- A reported M-Pesa receipt is matched against a uniquely recorded completed transaction, KCSE index, and minimum payment amount. A matching transaction can activate the account automatically.
- Unmatched reports remain pending for admin review. The student can check status from the confirmation screen. The admin can review proof and approve or reject the report.
- No receipt is fabricated when a callback is missing metadata. Unmatched callback records are retried and retained for review.
- Failed payments remain visible in the admin dashboard; students retry only by starting another payment.
- Brevo email delivery uses `BREVO_API_KEY`, `BREVO_SENDER_NAME`, and `BREVO_SENDER_EMAIL`. Verify the sender address in Brevo. Calculation results and payment issue updates are emailed when these settings are present. SMTP remains an optional fallback using `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, and `SMTP_FROM`; use an app password where required. Defaults use STARTTLS on port 587; port 465 uses implicit TLS.

## Deployment

Install `requirements.txt` and run the app with Gunicorn, for example `gunicorn app:app`. Configure the existing MongoDB, Flask secret, and M-Pesa environment variables in the hosting service. Do not commit credentials or `.env` files.

The public sitemap is served at `/sitemap.xml`; search visibility depends on crawling, content quality, competition, and search engine decisions and cannot be guaranteed by the application.
