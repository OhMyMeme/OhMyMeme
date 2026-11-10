from collections.abc import Callable
from typing import NoReturn, ParamSpec, Protocol, TypeVar

P = ParamSpec("P")
R = TypeVar("R")


class RouteDecorator(Protocol):
    def __call__(self, callback: Callable[P, R]) -> Callable[P, R]: ...


class RouteApp(Protocol):
    def route(self, path: str, method: str = "GET") -> RouteDecorator: ...


class Response(Protocol):
    status: int
    content_type: str


class StaticResponse(Protocol):
    def set_header(self, name: str, value: str) -> None: ...


class Bottle(Protocol):
    response: Response

    def static_file(
        self, filename: str, *, root: str, mimetype: str = "auto"
    ) -> StaticResponse: ...

    def abort(self, code: int, text: str) -> NoReturn: ...
