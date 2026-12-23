# Runbook: the demo account

A shared account with sample files, so that a reviewer sees a lived-in product (DRO-115). The files
are in `scripts/demo/content/`. All of them were drawn, written or synthesised for this project
(the fonts inside the PDFs are Onest and Geologica, SIL Open Font License); the bakery and the trip
are made up.

The command works through the public site, like a visitor. It needs no database access and no
secret from GitHub.

## Make it (once)

Open sign-up (DRO-114) must be live, with the email code off. On the owner's computer, in the
repository:

```bash
PYTHONPATH=scripts uv run python -m demo create
```

It makes a random password, signs `demo@komora.example` up and uploads the files. The login goes to
`~/.config/komora/demo.env`, which only the owner can read. It is never printed: do not `cat` that
file in an agent session, and never copy it to the repository, Linear or a chat. The owner opens it
and gives the login to the reviewer.

If the connection breaks during sign-up, the account may exist all the same. Its login is then in
`demo.env.new` beside that file, until the next `create`: rename it to `demo.env` and run `restore`.

## Put the content back

```bash
PYTHONPATH=scripts uv run python -m demo restore
```

It deletes **everything** in the account and uploads the samples again, in a few seconds. It checks
first that the account's address is one this command makes, so it cannot empty a person's account.
Run it before a review, and at least every 30 days: that is how long the public link works.

If it stops half-way, run it again. `answered 429` means that the account started 60 uploads within
the hour (a visitor's count too): wait for the next hour.

## The public link

A link needs a verified email (ADR-011), and `.example` addresses receive no mail. On purpose: nobody
can take the account over with a password reset. Without this step everything but the link is there.

To have the link, mark this one account as verified, once, after `create`. It is a write to the
production database, so the owner has to know about it first. On the Neon branch `main`, database
`neondb`:

```sql
UPDATE neon_auth."user" SET "emailVerified" = true WHERE email = 'demo@komora.example';
```

It must say `UPDATE 1`. Then run `restore`. To undo it, set the flag to `false`.

## A visitor changed the password

`restore` then says that it could not sign in. Make a new account:

```bash
PYTHONPATH=scripts uv run python -m demo create --replace
```

The new address is `demo-` and six characters, and the file holds the new login. The link needs the
step above again, with the new address. The old account stays, with at most 250 MB in it; delete its
user in the Neon Console (branch `main` → Auth) so that nobody can sign in to it.
