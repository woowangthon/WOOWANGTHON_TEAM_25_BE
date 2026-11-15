from rest_framework import serializers


class StrictStringField(serializers.CharField):
    def to_internal_value(self, value):
        if not isinstance(value, str):
            raise serializers.ValidationError("문자열만 허용됩니다.")
        return super().to_internal_value(value)


class LoginSerializer(serializers.Serializer):
    username = StrictStringField(max_length=150)
    password = StrictStringField(
        min_length=12, max_length=1024, trim_whitespace=False, write_only=True,
    )


def user_identity(user):
    return {"id": user.pk, "username": user.get_username()}
