# Sending email

Sending is optional and off by default. You can always send from your normal mail app and log it as an activity.

The app never sends on its own. Each message needs a preview and a click on **Confirm Send**. API tokens can create and edit drafts but cannot send them.

## Set it up

Add these to your environment file:

```dotenv
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.example.com
EMAIL_PORT=587
EMAIL_HOST_USER=your-username
EMAIL_HOST_PASSWORD=your-password
EMAIL_USE_TLS=True
EMAIL_USE_SSL=False
DEFAULT_FROM_EMAIL=Your Name <you@example.com>
CRM_EMAIL_REPLY_TO=you@example.com
CRM_EMAIL_SIGNATURE=Your Name\nyou@example.com
CRM_EMAIL_ENABLED=True
```

There are no built-in sender defaults. Sending stays blocked until the sender, reply-to and signature are set. Use TLS or SSL, not both. `\n` in the signature becomes a line break.

Restart the app. Superusers can send; give other accounts **Can send outbound email using the configured sender** in `/admin/`. Then use **Account → Outbound email → Send Test Email**.

In development, the default console backend prints messages instead of sending them. With `DEBUG=False`, only the SMTP backend is accepted.

## Drafts

The signature is added once, on preview and send, so leave it out of the body. Drafts keep the sender and signature from their last save; after changing those settings, save outstanding drafts again. A preview expires after an hour, or as soon as the draft is edited.

## What each status means

| Status | Meaning |
| --- | --- |
| Draft | Not attempted |
| Sending | In progress, or interrupted. Don't resend. |
| Accepted | Your mail server accepted it. This doesn't prove delivery. |
| Failed | Definitely not sent. Copy it to a new draft to try again. |
| Unknown | The result can't be determined. Check with your provider first. |

Each record gets one send attempt, so a double-click can't send twice. An accepted email is logged as an activity. If logging fails, use **Create Missing Activity**; it does not resend.

To mark interrupted sends as Unknown and add missing activities, run:

```bash
python manage.py reconcile_outbound_email
```

It never sends anything.

## Turn it off

Set `CRM_EMAIL_ENABLED=False` and restart. Drafts and history remain. Task reminders use the same mail server settings but are controlled separately; see [notifications](notifications.md).
