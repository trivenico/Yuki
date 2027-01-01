# Skill dependency compatibility planning

Yuki now supports bounded, read-only dependency declarations for data-only installed skill packs. A dependency plan checks installed skill versions, Python distribution versions and Python runtime constraints; it detects missing dependencies and skill dependency cycles and produces dependency-first order.

The planner does not install packages, resolve package indexes, create environments, execute skill code or grant permissions. Its numeric dotted-version syntax is intentionally narrower than PEP 440. Unsupported version formats must be treated as unknown/incompatible rather than guessed. A passing plan is not a safety approval or authorization to execute a skill.

For Agent Skills Markdown, Yuki-specific `skill_version`, `dependencies`, and `python_compatibility` frontmatter fields are validated and retained. Existing skill packs remain compatible through defaults. This does not imply full Claude Code/Agent Skills ecosystem compatibility.
