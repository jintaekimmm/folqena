"""
계정·프로젝트 서비스의 거부 코드(AccountError)를 고정 HTTP 상태와 오류 코드로 바꾼다.
"""

from fastapi import HTTPException

from api.services.accounts import AccountError

ACCOUNT_ERROR_STATUS: dict[str, int] = {
    "INVALID_CREDENTIALS": 401,
    "ACCOUNT_LOCKED": 423,
    "INVALID_LOGIN": 422,
    "WEAK_PASSWORD": 422,
    "LOGIN_TAKEN": 409,
    "LAST_SYSTEM_ADMIN": 409,
    "SELF_DEACTIVATION": 409,
    "USER_NOT_FOUND": 404,
    "MEMBER_NOT_FOUND": 404,
    "ALREADY_MEMBER": 409,
    "LAST_PROJECT_ADMIN": 409,
}


def account_http_error(error: AccountError) -> HTTPException:
    """
    거부 코드를 HTTP 오류로 바꾼다. 표에 없는 코드는 400이다.

    :param error: 서비스가 올린 거부.
    :return: 같은 코드를 detail에 담은 HTTP 오류.
    """

    status = ACCOUNT_ERROR_STATUS.get(error.code, 400)
    return HTTPException(status, detail={"code": error.code})
