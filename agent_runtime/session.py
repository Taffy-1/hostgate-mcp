from dataclasses import dataclass, field
from pathlib import Path
from datetime import datetime, timezone

@dataclass(frozen=True, slots=True)
class AgentSession:
    session_id: str
    workspace: Path
    goal: str
    instructions: tuple[str, ...] = field(default_factory=tuple)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

class ProjectInstructionLoader:
    FILENAMES=("AGENTS.md","CLAUDE.md",".agent/instructions.md")
    def load(self, workspace):
        root=Path(workspace).resolve()
        return tuple((root/x).read_text(encoding="utf-8").strip() for x in self.FILENAMES if (root/x).is_file() and (root/x).read_text(encoding="utf-8").strip())
