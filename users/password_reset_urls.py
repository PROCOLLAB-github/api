from collections.abc import Mapping

from django.urls import path
from django_rest_passwordreset.views import (
    ResetPasswordConfirm,
    ResetPasswordRequestToken,
    ResetPasswordValidateToken,
)
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from core.throttling import PostOnlyScopedRateThrottle

app_name = "password_reset"


class ThrottledResetPasswordRequestToken(ResetPasswordRequestToken):
    throttle_classes = [PostOnlyScopedRateThrottle]
    throttle_scope = "auth_reset_password"

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except ValidationError as error:
            # Version 1.4 reports unknown accounts as an email error after validation.
            if (
                not isinstance(request.data, Mapping)
                or "registration_program_id" not in request.data
                or not isinstance(error.detail, dict)
                or set(error.detail) != {"email"}
                or not self.get_serializer(data=request.data).is_valid()
            ):
                raise
            return Response({"status": "OK"})


urlpatterns = [
    path("", ThrottledResetPasswordRequestToken.as_view(), name="reset-password-request"),
    path("confirm/", ResetPasswordConfirm.as_view(), name="reset-password-confirm"),
    path(
        "validate_token/",
        ResetPasswordValidateToken.as_view(),
        name="reset-password-validate",
    ),
]
