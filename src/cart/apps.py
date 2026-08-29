from django.apps import AppConfig


class CartConfig(AppConfig):
    name = "cart"

    def ready(self) -> None:
        # Imported for its side effect: the module connects the login handler that
        # merges an anonymous cart into the account's own (cart.signals).
        from cart import signals  # noqa: F401
