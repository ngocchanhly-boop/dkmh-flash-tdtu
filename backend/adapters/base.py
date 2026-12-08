"""Abstract PortalAdapter interface for university course registration portals."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import List, Optional

from backend.models import Course, Section, StudentProfile


@dataclass
class RegistrationResult:
    """Outcome of attempting to register or drop a section."""

    success: bool
    code: str  # "OK" | "FULL" | "CONFLICT" | "ALREADY_REGISTERED" | "VERIFICATION_REQUIRED" | "AUTH_REQUIRED" | "ERROR"
    message: str
    section: Optional[Section] = None
    challenge: Optional[dict] = None


class PortalAdapter(ABC):
    """Unified interface for both Sandbox and Live university portals."""

    mode: str = "base"

    @abstractmethod
    def login(self, mssv: str, password: str = "", cookie: str = "") -> StudentProfile:
        """Authenticate student and establish session."""

    @abstractmethod
    def logout(self) -> None:
        """Clear active session."""

    @abstractmethod
    def get_profile(self) -> Optional[StudentProfile]:
        """Return currently authenticated student profile, if any."""

    @abstractmethod
    def list_courses(self, query: str = "") -> List[Course]:
        """Fetch available courses and their sections."""

    @abstractmethod
    def get_registered(self) -> List[Section]:
        """Fetch currently registered sections for the student."""

    @abstractmethod
    def register_section(self, section_id: str, verification: Optional[dict] = None) -> RegistrationResult:
        """Attempt to register a specific section (with optional CAPTCHA/password confirmation)."""

    @abstractmethod
    def drop_section(self, section_id: str) -> RegistrationResult:
        """Drop a previously registered section."""
