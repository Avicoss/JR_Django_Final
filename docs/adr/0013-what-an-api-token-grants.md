# 13. What an API token grants, and what signing out takes back

Status: accepted (2026-08-30)

## Context

The storefront authenticates with sessions, as the assignment requires. External clients
get JSON Web Tokens instead. Two schemes now answer for the same accounts, and the places
they differ are the places somebody will assume they do not.

## Decision

Tokens are returned in the response body, never in a cookie. A cookie would need CSRF
protection of its own and would put two authentication schemes on one request.

Refresh tokens rotate. Spending one blacklists it and issues another, so a captured
refresh token works at most once and the theft surfaces as the real client being refused.

Signing out blacklists the refresh token.

**An access token already issued cannot be taken back.** It is verified from its signature
and never reaches the database, so nothing revokes it: it works until it expires. That is
why the access lifetime is five minutes rather than an hour — the window is the revocation
delay, and a test named for the boundary pins it so the next reader does not have to trust
this paragraph. Revoking access properly would mean a blacklist lookup on every
authenticated request, which is a different system and has not been built.

Brute-force protection covers the API login as well as the storefront's, and one address
in five capitalisations is one account to it.

## Consequences

A client that signs out is still, for up to five minutes, holding something that works.
Anything that must stop immediately — a compromised account, a dismissed employee — needs
the account deactivated, not the session ended.

Rotation refuses a replayed refresh token but does not revoke the family it came from. The
failure mode is worth naming rather than discovering: a thief who uses a stolen token
first gets a working pair, and the legitimate client is the one refused. Both are then
locked out only if somebody notices and deactivates the account. Revoking every descendant
of a replayed token is the accepted answer to this and is not implemented.

Registration never passes through `authenticate()`, so the brute-force counter does not see
it at all. It needs a rate limit of its own, and so does login — the counter stops guessing
at one account, not flooding from one caller.

The API does not fire the signal the storefront uses for signing in. Nothing is lost by
that: the signal exists to fold an anonymous cart into an account, and a stateless call has
no anonymous cart. Firing it would run a storefront side effect from a request that has no
storefront.
