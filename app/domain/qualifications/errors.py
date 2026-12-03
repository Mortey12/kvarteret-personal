"""Errors carry data and an English message for the log, never text for the user."""

from __future__ import annotations


class QualificationsError(Exception):
    pass


class NotPermittedError(QualificationsError):
    def __init__(self, group_id: int) -> None:
        super().__init__(f"The actor may not manage qualifications in group {group_id}.")
        self.group_id = group_id


class NotFoundError(QualificationsError):
    def __init__(self, kind: str, item_id: int) -> None:
        super().__init__(f"{kind} {item_id} does not exist.")
        self.kind = kind
        self.item_id = item_id


class QualificationNotFoundError(QualificationsError):
    """There is no qualification for this volunteer, group and place kind."""

    def __init__(self, volunteer_id: int, group_id: int, place_kind: str) -> None:
        super().__init__(
            f"Volunteer {volunteer_id} has no {place_kind} qualification in group {group_id}."
        )
        self.volunteer_id = volunteer_id
        self.group_id = group_id
        self.place_kind = place_kind
