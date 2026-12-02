import pytest
from botocore.exceptions import ClientError

from clearance.client import PERMANENT_SUFFIX, login

PW = "Clearance#2026Demo"


class Idp:
    """Cognito stand-in: a user whose current password is `current`; temp=True means NEW_PASSWORD_REQUIRED on first sign-in."""

    def __init__(self, current, temp):
        self.current, self.temp, self.attempts = current, temp, []

    def initiate_auth(self, ClientId, AuthFlow, AuthParameters):
        self.attempts.append(AuthParameters["PASSWORD"])
        if AuthParameters["PASSWORD"] != self.current:
            raise ClientError({"Error": {"Code": "NotAuthorizedException"}}, "InitiateAuth")
        if self.temp:
            return {"ChallengeName": "NEW_PASSWORD_REQUIRED", "Session": "s"}
        return {"AuthenticationResult": {"IdToken": "token"}}

    def respond_to_auth_challenge(self, ClientId, ChallengeName, Session, ChallengeResponses):
        assert ChallengeName == "NEW_PASSWORD_REQUIRED" and ChallengeResponses["NEW_PASSWORD"] == PW + PERMANENT_SUFFIX
        self.current, self.temp = ChallengeResponses["NEW_PASSWORD"], False
        return {"AuthenticationResult": {"IdToken": "token"}}


def test_first_sign_in_completes_the_new_password_challenge():
    idp = Idp(current=PW, temp=True)
    assert login("c", "analyst1", PW, "r", idp=idp) == "token"
    assert idp.current == PW + PERMANENT_SUFFIX
    assert login("c", "analyst1", PW, "r", idp=idp) == "token"  # later sign-ins use the permanent password


def test_user_with_a_normal_permanent_password_signs_in():
    assert login("c", "analyst1", PW, "r", idp=Idp(current=PW, temp=False)) == "token"


def test_wrong_password_still_fails():
    with pytest.raises(ClientError):
        login("c", "analyst1", "WrongPassword123", "r", idp=Idp(current=PW, temp=False))
