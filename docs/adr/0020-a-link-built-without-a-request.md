# 20. A link built without a request

Status: accepted (2026-08-31)

## Context

Every absolute address this shop has produced so far has been built from the request that
asked for it. The sitemap does it, the canonical and hreflang links do it, the payment
return address does it, and so does the password reset link. That was a decision rather
than a habit: `django.contrib.sites` is installed nowhere, and the sitemap's own comment
says why -- a domain read from the request is the only answer that stays right behind a
CDN, in front of two hostnames, and in every environment, without anybody remembering to
update a row in a table.

The abandoned-cart email breaks that, and it is the first thing to. It is sent from a
worker processing an outbox row (ADR 0004), which by construction has no request: the
transaction that queued the message finished long ago, and the customer who left the cart
is not asking for anything. The message carries a link to the cart and a link to stop
receiving these, and both have to be absolute, because they are read in a mail client.

## Decision

`SHOP_BASE_URL` names the scheme and host, read from the environment, and it is used
**only** where there is no request to build an address from.

Everything with a request keeps building from it. This is not a migration towards a
configured hostname; it is the exception, and it stays one. A view that reaches for
`SHOP_BASE_URL` is a view that had a request and did not use it.

`django.contrib.sites` is still not installed. It would answer the same question with a
database row that has to be edited by hand per environment and that nothing checks -- one
more way for a deployment to be wrong, in exchange for a lookup we do not need anywhere a
request exists.

## Consequences

The setting has to be right, and being wrong is quiet in the way this project has learned
to distrust: mail goes out with links to a host that is not the shop's, every one of them
resolving somewhere or nowhere, and no error is raised on either side. Nothing in the
application can detect it, because the value it would compare against is the one being
configured. It belongs with the Ingress hostname in the deployment overlay, and the two
have to agree for the same reason `TRUSTED_PROXY_COUNT` has to match the proxy in front of
the pods (ADR 0014): both are facts about the deployment that only the deployment knows.

The default is the Compose address, so a fresh clone sends working links to itself.

Any later message sent from a worker inherits this -- an order shipped, a review invited, a
back-in-stock notice. Each of them will want a link, none of them will have a request, and
the answer is already here rather than invented again per consumer.

One thing it does not solve. Product images in mail are absolute addresses too, and they
come from object storage rather than from this application, so they are governed by
`AWS_S3_CUSTOM_DOMAIN` and not by this setting. The abandoned-cart message therefore ships
without pictures: the query behind it already loads them, and rendering them is a template
change on the day somebody establishes that a media URL is reliably absolute from a worker.
Nothing about that was established here, and a broken image in a marketing email is worse
than no image.
