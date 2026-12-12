# Message-writing rules — design

Date: 2026-12-12 · Status: agreed in discussion, awaiting spec review
Branch: `feat/project-context-both-clients` (build copy; ships with the Phase B swap)

## 1. Goal

Whenever the user asks either client (Claude Code or Codex) to write, rewrite, shorten or reply to
a message, email, draft, note or outreach, the result follows one agreed rule set: the right
formality, warm and human, easy to say yes to, and ready to copy.

## 2. Decisions taken in discussion

| Topic | Decision |
|---|---|
| Relation to the existing Communication Playbook | Build on it: the playbook is the base, these rules sit on top. |
| Formality when clues are unclear | Write semi-formal and say so in the tone line. |
| Remembering people | Save each person's tone in their people file automatically and say so; "forget that" undoes it. |
| Output | One short line (tone and anything noted), then the clean message. |
| Where the rules live | Option A: a `message-writing` skill in the repo. Revised 2026-12-12 by the user: the playbook ships inside the skill so setup installs it on every computer. |

## 3. The rule set (the skill's content)

**Tone**
1. Choose formal, semi-formal or informal from clues, strongest first: the user's explicit request;
   the other person's own tone when replying (at most one level away from it); who it is to
   (clients, senior people, officials, banks, HR and first contacts lean formal; colleagues and known
   client contacts semi-formal; friends, family and close teammates informal); the channel (email,
   LinkedIn and letters lean formal; Slack, Teams and WhatsApp informal); the stakes (complaints,
   apologies, money, legal, job applications and bad news move one level more formal).
   Unclear → semi-formal.
2. Level shapes:

   | Level | Greeting | Style | Sign-off |
   |---|---|---|---|
   | Formal | "Dear Ms. Khan," | Full sentences, no slang or emoji, polite requests | "Kind regards," + full name |
   | Semi-formal | "Hi Sara," | Friendly, professional, short sentences, no slang | "Thanks," / "Best," + first name |
   | Informal | "Hey Sara" or none | Relaxed, short, everyday words, emoji only if they use them | "Cheers" or none |

3. Remember each person's tone in the active space's people file (`<space>/people/<Name>.md`, a
   `Tone:` line) and report it ("Noted: Sara Khan → semi-formal"). "Forget that" removes the line.
   A saved tone is used next time unless the user or a stronger clue says otherwise.
4. Warm by default; enthusiastic only for genuinely good news.
5. Thank for something specific and real, at most once per message.

**Getting a reply**
6. The first line gives the reason or is about them; no warm-up line.
7. Write about the reader's benefit; "you" more than "I".
8. One clear, easy ask, with options or a yes/no question.
9. Specific details, never generic praise.
10. Honest persuasion: no fake urgency, invented deadlines, consent or promises.

**Style**
11. Clear, conversational, natural; never robotic, repetitive or exaggerated.
12. Paragraphs of 1-3 sentences; emails under about 150 words unless the content needs more.
13. No em dashes (—), en dashes (–) or spaced hyphens used as dashes; use commas, periods, colons
    or parentheses.
14. No AI giveaways: "delve", "I hope this (email) finds you well", "don't hesitate to reach out",
    "I wanted to touch base", "I'm reaching out to", "excited to"; at most one exclamation mark.
15. Email subject lines: short and saying what the email is for.

**Content and output**
16. Keep the user's meaning and every detail they give; invent no facts, names, dates or commitments.
17. Output: one short line (`Tone: semi-formal · Noted: Sara Khan → semi-formal`), then the clean
    message: no quotation marks, headings or explanations. Drafting never sends anything.
18. Base: the Communication Playbook shipped with the skill (§4.2). A later explicit
    instruction from the user overrides any rule here for that message.

## 4. Architecture

### 4.1 Skill (public, in the repo)
- `home/skills/message-writing/SKILL.md`, containing §3. Its description triggers on writing,
  rewriting, shortening or replying to any message, email, draft, note, reply or outreach.
- Reaches both clients and every company cabinet through the installer's existing skill linking
  (`~/.claude/skills`, `~/.agents/skills`); no new install mechanism.
- One line in the always-loaded rules (in `principles.md`): messages, emails, drafts and replies
  follow the `message-writing` skill. Other wording is trimmed so the rules stay under the
  24,576-byte target.

### 4.2 Playbook (ships with the skill)
- `home/skills/message-writing/references/` holds `communication-playbook-full-text.md` (all 54
  pages) and the original PDF, copied from the Claude app's installed plugin. They are tracked in
  git, so the installer's existing skill link carries them to every computer for both clients.
- The repository is public: committing and pushing publishes the playbook. The user chose this on
  2026-12-12; the text was checked first for emails, phone numbers and names (none found).

### 4.3 Claude app chat
- Setup reaches Claude Code and Codex only. Skills in the normal Claude chat (claude.ai and the
  app's chat window) belong to the Claude account, not the computer, so setup cannot place them.
  The already installed playbook plugin keeps working there; adding these rules to it is optional
  and a one-time account action by the user.

## 5. Edge cases
- No recipient or channel given: use clues from the request; unclear → semi-formal.
- The user dictates exact wording: keep it; apply only rules 13-14 and say if a rule had to bend.
- Bad news, apologies, condolences: no enthusiasm, no exclamation mark; playbook apology pattern.
- Non-English request or thread: write in that language; the same rules apply.
- People files are inside company walls: a person's tone is saved and read only in that space.
- Several versions requested: each version follows every rule; one tone line per version.

## 6. Acceptance criteria and tests
- The skill exists, names every rule area, and states the semi-formal default and the dash rule
  (rule-file test).
- `principles.md` points to the `message-writing` skill (existing "skills named by rules exist" test).
- Always-loaded rules stay under the 24,576-byte target (`project-context rules-budget`).
- Both playbook files exist in the skill's `references/` folder, all 54 pages are present, and nothing
  about the skill is git-ignored.
- Installer self-test and the existing installer tests pass; the skill is linked for both clients.
- A sample drafting run in each client shows the tone line and a dash-free message (manual check
  after the swap; recorded as not verified until then).

## 7. Out of scope
- Sending messages, connecting mail or chat apps, or saving drafts in them.
- Uploading the desktop skill (the user does this).
- Signature details and default language rules (not yet discussed; can be added later).
- Commits and pushes: only when the user asks.
