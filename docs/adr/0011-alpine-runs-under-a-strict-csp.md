# 11. Alpine runs under a strict CSP, so components are named, not written inline

Status: accepted (2026-08-29)

## Context

The storefront gets its interactivity from HTMX and Alpine (ADR 0001). Alpine's ordinary
build evaluates the contents of `x-*` attributes by constructing functions from strings,
which a Content Security Policy only permits with `'unsafe-eval'` in `script-src`.

`'unsafe-eval'` is the difference between a cross-site scripting bug that fails and one
that runs. This shop will take card details and delivery addresses. The convenience of
writing `x-on:click="open = !open"` is not worth buying with it.

## Decision

The CSP build of Alpine, and a policy with neither `'unsafe-eval'` nor `'unsafe-inline'`
in `script-src` **or** `style-src`.

State and behaviour are registered in JavaScript and referenced by name:

    Alpine.data("disclosure", () => ({
        isOpen: false,
        toggle() { this.isOpen = !this.isOpen; },
    }));

A directive value is a bare property or method name — `x-show="isOpen"`,
`x-on:click="toggle"` — never an expression.

`style-src` stayed closed as well. HTMX injects a stylesheet for its loading indicator on
boot; that is switched off through `htmx-config` and the two rules are written into the
project stylesheet instead. Alpine's `x-show` writes through the CSSOM, which CSP does not
govern, so it needs nothing.

HTMX, Alpine and the fonts are served from this origin. A shop whose cart stops working
because someone else's CDN is down has outsourced its checkout to a stranger.

## Consequences

An expression left in a directive **fails silently**. The component simply does not react:
no console error, no exception, nothing in the network log. Reviewing a template therefore
means reading the value of every `x-*` attribute, not only the markup around it. This is
the sharp edge of the decision and the reason it is written down rather than left in a
comment.

Behaviour that would have been three inline characters becomes a named component in
`storefront.js`. That is more ceremony for a toggle and better for anything larger, since
the logic ends up somewhere testable rather than spread across templates.

`x-show` sets `display` as an inline declaration, so a stylesheet that needs to override it
has to say `!important`. That is how one piece of markup is collapsible on a phone and
permanently open on a desktop.

Keeping `style-src` closed cost two copied CSS rules. If a future library insists on
injecting styles and offers no way to stop it, that library is the thing to reconsider —
not the directive.
