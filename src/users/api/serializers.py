"""What the JWT endpoints accept, plus TokenPairSerializer, which documents what one of
them returns.

Neither serializer here decides anything about an account. Who may sign in is settled by
Django's own authentication backends, exactly as it is for the storefront's login form;
whether a new account gets created is settled by users.services.register_user, the same
call users.views.register makes. What is specific to this module is only the shape of
the JSON and the one fold ADR 0008 asks for on the way in.
"""

from typing import Any

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from users.models import User, canonical_email


class EmailTokenObtainPairSerializer(TokenObtainPairSerializer):
    """The stock pair serializer with the address canonicalised before it is looked up.

    No field has to be renamed: TokenObtainSerializer names its login field after
    User.USERNAME_FIELD, which ADR 0008 already made "email". What it does not do is fold
    the case, and ModelBackend.authenticate matches the stored column exactly, so an
    address typed back as Angler@ would be told there is no such account. The storefront
    has the same fold in users.forms.LoginForm.clean; one identity, one spelling, on both
    doors.

    The refusal itself is untouched. simplejwt answers an unknown address and a wrong
    password with the same "No active account found with the given credentials", which is
    the property task 4.0 protects on the web side, and ModelBackend hashes a throwaway
    password for an address it did not find so that the two also take the same time.
    """

    def validate(self, attrs: dict[str, Any]) -> dict[str, str]:
        attrs[self.username_field] = canonical_email(attrs[self.username_field])
        return super().validate(attrs)


class TokenPairSerializer(serializers.Serializer[Any]):
    """The access and refresh pair LoginView answers with. Never instantiated at
    runtime -- it exists only so the schema has a response shape to show.

    simplejwt's TokenObtainPairSerializer assembles that response dict by hand inside
    validate() instead of declaring output fields, so there is nothing else for
    drf-spectacular to read the response shape off.
    """

    access = serializers.CharField()
    refresh = serializers.CharField()


class RegistrationSerializer(serializers.Serializer[User]):
    """An address and a password, held to the storefront's own rules and nothing more.

    Deliberately not a ModelSerializer over User. That would put a uniqueness validator on
    the address, and a 400 saying "this email is already taken" is a way to ask the shop
    which of a list of addresses has an account here -- the leak task 4.0 closed on the
    web. Whether the address is free is decided once, inside register_user, by attempting
    the insert; it is never reported back.
    """

    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, style={"input_type": "password"})

    def validate_email(self, value: str) -> str:
        return canonical_email(value)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        try:
            # An unsaved User carrying the address, because that is what
            # UserAttributeSimilarityValidator compares the password against -- the same
            # instance BaseUserCreationForm hands the validators for the web form. No
            # confirmation field: a browser needs one because the visitor types blind,
            # an API client has the string it just sent.
            validate_password(attrs["password"], User(email=attrs["email"]))
        except DjangoValidationError as error:
            raise serializers.ValidationError({"password": error.messages}) from error
        return attrs
