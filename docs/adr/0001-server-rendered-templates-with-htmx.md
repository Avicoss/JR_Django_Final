# 1. Server-rendered templates with HTMX

Status: accepted (2026-08-28)

## Context

The storefront needs interactive behaviour — cart updates, catalogue filters,
pagination, quantity changes — without a full page reload on every action. The obvious
modern answer is a separate single-page frontend talking to the REST API.

Two constraints push against that. Search traffic is the main acquisition channel for a
tackle shop, and server-rendered HTML remains the cheapest way to get correct indexing
and a fast first paint. The assignment also requires Django templates and session
authentication for the web interface.

## Decision

The storefront is rendered by Django templates. Interactivity comes from HTMX for
server-driven partial updates and Alpine.js for small client-only state such as
dropdowns and image galleries. No build step, no bundler, no client-side router.

The REST API exists in parallel for external clients. It is not the storefront's data
source.

## Consequences

Time to first byte stays low and every page is indexable without extra work. There is
no second deployment target and no duplication of state between client and server.

Partial templates become a real part of the design: any fragment HTMX can swap has to
render standalone.

Heavily interactive screens would be awkward here. If one appears, it gets its own
decision rather than being forced into HTMX.

Business logic stays in services, so replacing the storefront with a client-side
application later touches only the presentation layer.
