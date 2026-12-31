"""What an account of this app holds beyond the shared one (``fundament.users``)."""

from __future__ import annotations

from dataclasses import dataclass, field

from fundament import users


@dataclass
class Account(users.Account):
    emails: list[str] = field(default_factory=list)     # sender addresses the mail inbox accepts
    mail_area: str = ""           # area mails of this person are meant for, "" = own area

    def own_area(self) -> str:
        """Area a mail from this person goes to: the set one, else the area named like the
        account, else the only area with write access, else none (chosen when filing)."""
        if self.mail_area:
            return self.mail_area
        if self.name in self.areas or (self.is_admin and not self.areas):
            return self.name
        writable = [a for a, p in self.areas.items() if p == "write"]
        return writable[0] if len(writable) == 1 else ""

    def public(self) -> dict:
        return {**super().public(), "mail_target": self.own_area()}
