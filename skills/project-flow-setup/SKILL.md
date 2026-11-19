---
name: project-flow-setup
description: Configure any local Git project for DevConductor by scanning repository facts and skills, validating safe repository/docs/worktree boundaries, and generating a versioned Project Profile JSON. Use when the user asks to configure, initialize, migrate, or reuse DevConductor in another project; mentions DevConductor or Project Flow/Profile; or wants project paths, Git worktrees, stage skills, and verification sources configured through one skill.
---

# DevConductor Project Setup

Configure a project without modifying its code, creating a Worktree, starting implementation, committing, fetching, pushing, or merging. Keep the generated Profile beside the shared console so it remains the single configuration entrypoint.

The controller references [references/task-runtime-contract.md](references/task-runtime-contract.md) by absolute path and SHA-256 during execution. Do not inline it into generated Profiles or load it during normal project discovery; inspect it only when validating DevConductor runtime-context behavior.

## Workflow

1. Resolve the user-supplied absolute path with `git rev-parse --show-toplevel`.
2. Read the repository `AGENTS.md` and the smallest relevant docs/Skill indexes. Search project roots such as `Doc/Skills`, `Docs/Skills`, `.codex/skills`, and `.agents/skills`; inspect symlink targets before treating a same-name Skill as belonging to this project.
3. Identify:
   - workspace, repository, docs, HTML task, and Worktree roots;
   - current/default base branch and Worktree name prefix;
   - Plan directory and project fact entrypoints;
   - discussion, plan, execution, acceptance-fix, and review Skills;
   - verification/log sources and whether Submodules are required.
4. Select directories without asking the user to reorganize the repository:
   - keep the primary repository at its existing Git root;
   - reuse an explicit or already-existing sibling/project docs root and external Worktree root;
   - when no project convention exists, use the per-user managed fallback `~/ProjectFlowData/<project-id>/docs` and `~/ProjectFlowData/<project-id>/worktrees`;
   - treat Worktrees as console-managed isolated execution directories; the user does not need to manage Git Worktree commands manually.
5. Ask only for missing choices that materially change behavior, such as multiple credible existing roots. Do not ask for facts the scan can establish.
6. Read [references/profile-schema.md](references/profile-schema.md) when changing fields or validating a nonstandard layout.
7. Run `scripts/configure_project.py` with `--dry-run` first. Report which existing roots were reused, which managed fallbacks were selected, the branch, Skill chains and their resolved files or source errors, warnings, and target Profile path.
8. After user confirmation, rerun without `--dry-run`. Use `--force` only after explicit approval to replace an existing Profile.
9. Run the console's profile tests or at minimum load the generated JSON through `server.py --profile <path> --help` and report the launch command.

## Command Pattern

```bash
python3 scripts/configure_project.py /absolute/project/path --dry-run
python3 scripts/configure_project.py /absolute/project/path
```

Add explicit options only when discovery is wrong or the user selected a different behavior. Prefer repeated stage options such as `--execution-skill workmission` over editing JSON manually.

`skills` continues to select stage names. Optional `skillSources` binds a name to a specific `SKILL.md` when discovery is ambiguous or a shared source is intended:

- `--project-skill-source NAME=Doc/Skills/NAME/SKILL.md` records a repository-relative source that resolves inside the task's selected Worktree, or `repoRoot` before a Worktree is bound. It must not escape that checkout through a symlink.
- `--shared-skill-source NAME=/absolute/shared-skills/NAME/SKILL.md` records an absolute shared source. First confirm that its actual scope and the project's rules permit its use; explicit registration does not override project rules or authorize its actions.
- Without an explicit source, the resolver checks the active checkout first, then allowed personal Skill roots. Multiple different files, rejected cross-checkout links, and missing files remain visible; do not silently use another project's same-name Skill or invoke an unresolved name.
- The recorded path and SHA-256 identify the resolved source content. They do not prove that an Agent read or followed it, or that a task passed verification.

## Safety Contract

- Require an absolute input path and a real, non-detached Git root.
- Stop on unfinished Merge, Rebase, Cherry-pick, or Revert state.
- Require the Worktree root to remain outside the primary repository.
- Do not move the primary repository or require the user to adopt manual Git Worktree habits.
- Treat Profile values as data. Never place shell snippets or arbitrary commands in a Profile.
- Keep `projectFacts`, `planTemplate`, and `planRelativeDir` repository-relative and free of `..`.
- A dry-run must not create directories or files.
- Writing a Profile must not edit the target repository.
- Do not create a Worktree, run Codex execution, start the service, Commit, Push, or Merge unless the user separately requests that action.

## Handoff

Report the absolute Profile path, detected base branch, configured stage Skills with concrete source paths/status, warnings, and exact launch command. If a configured Skill is unresolved, rejected, or conflicting, report the affected stage and source repair needed before calling the setup complete. Source errors do not authorize a fallback to another project.
