"""The shape of every error this API returns, documented once and reused everywhere.

core.api.exceptions.domain_exception_handler is the one place that builds this body,
for every resource in the API. `code` is the stable part a client switches on; `detail`
is the exception's own English sentence, kept for a human reading the response by hand.
Some codes carry further fields of their own -- InsufficientStock's `variant_sku`,
`requested` and `available` among them -- which this does not enumerate: a client that
reads `code` and `detail` already has the whole contract, and the extra fields are
named next to the code that carries them, in each view's own schema.
"""

from typing import Any

from rest_framework import serializers


class ErrorResponseSerializer(serializers.Serializer[Any]):
    code = serializers.CharField()
    detail = serializers.CharField()
