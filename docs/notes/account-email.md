# Account email and password recovery (T1.15)

## Deploy

1. Configure the same database as the app and run `alembic upgrade head` before starting the
   new app. Revision 0003 preserves 0002 accounts and their roles. Users sign in again once.
2. Set `PUBLIC_BASE_URL` to the real app origin. Use HTTPS in production. Configure
   `AUTH_SMTP_HOST`, `AUTH_SMTP_PORT`, `AUTH_SMTP_MODE`, `AUTH_MAIL_FROM` and, if the
   relay requires it, `AUTH_SMTP_USERNAME` and `AUTH_SMTP_PASSWORD` in the runtime environment.
   Choose `starttls` (normally 587) or `tls` (normally 465) as required by the relay. Keep
   credentials in the server's ignored environment file and verify the sender with the provider.
   Turn off link tracking for account mail. Admin sessions expire after eight hours by default.
3. On production, public signup and recovery stay off until mail is configured. Existing
   users can still sign in. They can verify their original address in Account to enable student
   recovery. Their email remains the login identifier.
4. Smoke-test mail with accounts your team controls. For a development-only SMTP sink listening
   on loopback, use `AUTH_SMTP_MODE=plain` and omit SMTP credentials. Use an SMTP sink rather
   than a real user mailbox in automated tests.

## Change emails

The same relay sends emails about significant changes of planned or registered activities
(rules: [module M04](../modules/M04_Regulation_and_Notifications.md)). They are off until switched on.

1. Deploy with revision 0011 applied and SMTP configured.
2. Set `CHANGE_EMAIL_SINCE` in the server environment file to the current time **with its offset**,
   for example `2026-12-13T09:00:00+07:00`, then recreate the app container. A restart alone keeps
   the old environment.
3. Check the app log for `change emails: on`. An empty, invalid or offset-less value logs `off`.
4. To switch off, empty the value and recreate the app container. After switching on again, set
   the new current time so that older notifications are not sent.

Smoke test with a team account: verify its email, plan an activity, have another account change
the activity's time, and leave the notification unread. One email arrives after about 10 minutes.
Repeat with the opt-out unticked on the Account page: no email arrives.

## Roll back

Stop the new app before running a schema downgrade. If reverting to any release before T1.15,
rotate `SECRET_KEY` before starting that release so previously issued stateless cookies cannot
be accepted again. Users will need to sign in. Keep `CALENDAR_TOKEN_KEY` unchanged so existing calendar tokens remain
readable. Review the backup and rollback checks in the
[production roadmap](../planning/05_Production_Roadmap_Plan.md).

## Manual verification

- Register with a test mailbox. The first form asks only for email. Visit the received link,
  set the display name and password, then sign in. Test a repeated link and an expired code.
- From two browser profiles, sign in to the same test student account. Request password reset
  and try both the old and new passwords. The previously signed-in profiles must ask for login.
- Check an unknown and a known email get the same response, and that the SMTP inbox receives
  a message only for an eligible account. Verify logs contain no addresses, passwords or codes
  and that an email code appears in the browser form, not in a request URL.
- Update the name in Account. Use a student to visit the admin area and confirm it is denied.
  Confirm the Account page contains only the signed-in user's account data.
- Use an active admin in a scratch environment to rehearse recovery. A trusted VPS operator
  runs `python -m scripts.recover_admin` in the app runtime, using its configured database.
  An operator supplies the identity and password interactively. Recovery revokes existing
  sessions, preserves the role, and leaves student accounts alone.

Transport and relay acceptance should be checked on the actual production domain with the
team's SMTP relay. CI uses controlled mail delivery and Postgres scratch databases.
