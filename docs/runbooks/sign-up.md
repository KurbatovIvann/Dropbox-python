# Runbook: open and close sign-up

Anybody may create an account with an email and a password, and is in at once (ADR-011, DRO-114).
The email code is needed only later, to create a public link. What keeps this safe is in the API:
20 new accounts a day per address, 200 a day in total, 250 MB per account and 2 GB for all
unverified accounts together.

The switches live in Neon Auth, not in our code, and act without a deploy. Project
`round-sound-66733895`, branch `main` (Neon Console: the branch → Auth → Settings). Preview
deployments use the same Neon Auth, so every change below changes previews too.

## Close sign-up

Use this when accounts are being created in bulk or the free storage is filling up.

1. Turn off sign-up with an email. In the Console, or:

   ```bash
   neon neon-auth config email-password update --disable-sign-up \
     --project-id round-sound-66733895 --branch main
   ```

2. Google sign-in is on in Neon Auth although the app has no button for it, and it makes accounts
   too. Remove it as well: `neon neon-auth oauth-provider delete --provider-id google` with the
   same `--project-id` and `--branch`.
3. Check: `/sign-up` answers "Sign-up is closed right now." and an existing account can still sign
   in. People who are in keep their files and their session.

To open it again: `--disable-sign-up false`. Google stays off; the app does not need it.

## Open it for the first time

Only after the limits (DRO-110, DRO-120, DRO-121, DRO-122) and DRO-114 itself run in production.
The API works with both settings, so nothing breaks in between; until step 1 people are still asked
for a code.

1. Turn off the email code:

   ```bash
   neon neon-auth config email-password update --require-email-verification false \
     --send-verification-email-on-sign-up false --send-verification-email-on-sign-in false \
     --project-id round-sound-66733895 --branch main
   ```

   Keep the verification method `otp`: the code for public links uses it.
2. Turn off "Allow localhost": `neon neon-auth domain allow-localhost disable` with the same
   `--project-id` and `--branch`. Local development does not need it: the dev server signs its own tokens.
3. Check on production: sign up with a new address, no code is asked, a small file uploads. Delete
   the test account in the Console afterwards.

## Go back to the state before DRO-114

1. Close sign-up as above. This alone stops new accounts.
2. Require the code again: `--require-email-verification --send-verification-email-on-sign-up
   --send-verification-email-on-sign-in`.
3. To bring the list of invited emails back, revert the DRO-114 PR. `DBX_ALLOWED_EMAILS` is no
   longer read, but leave it set in Vercel until open sign-up has proved itself: a rollback to an
   older deployment still needs it.
