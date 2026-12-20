# Contributing to UsageLoop

For the website, screenshots or README, start with the [positioning and release checks](docs/RELEASING.md#keep-the-reason-to-install-clear).

Bug reports, setup feedback, translations and pull requests all help. You don't
need to write code. Telling me [how setup went][feedback] is useful too.

For a bigger change, [open an issue][feature] first so we can agree on the
approach before you put time into it.

## Run it from source

You'll need Python 3.11 or later.

Windows:

```powershell
pwsh -NoProfile -File .\scripts\setup.ps1
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

Linux:

```bash
python -m venv .venv
.venv/bin/python -m pip install --require-hashes -r packaging/requirements.txt
.venv/bin/python -m pip install --editable . --no-deps --no-build-isolation
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -q
```

Tests use made-up accounts and never contact a provider. The
[guide](docs/guide.md) covers building the Windows installer and Linux archive.
[MAINTENANCE.md](docs/MAINTENANCE.md) covers what breaks when a provider changes
something, and how to track down a bug report.

To see the app with sample data, run `scripts/capture-ui-screenshots.py --interactive`.
It sends nothing.

## Before you open a pull request

- Keep it to one change, and add a test that fails without it.
- Include a screenshot for anything people will see.
- If you change English text, update every language. The tests check this.
  [Translation notes](docs/LOCALIZATION.md).
- Say what you tested and what you couldn't.

## Rules that keep people's accounts safe

These apply to every provider:

- Checking usage never sends a message.
- Automatic starts are off until someone turns them on.
- One start sends one small request. If it isn't clear whether it went through,
  don't send another until any window it opened would be over.
- Never read, copy or store sign-in files, tokens or conversations.
- Only show what the provider reports. Account totals can't tell you which app,
  model or message used them.
- Use a provider's supported features, not private endpoints.
- Don't tie a feature to one exact provider version. People update these apps
  all the time.

Please leave accounts, emails, tokens, prompts and conversations out of issues,
screenshots and test files. Report security problems [privately][security].

## Translations

Spanish, Portuguese, French and Japanese haven't been reviewed by native
speakers. If something reads oddly, a correction to one line is very welcome.

By contributing, you agree that your work is shared under the [MIT License](LICENSE).

[feedback]: https://github.com/benthompsondev/usageloop/issues/new?template=setup_feedback.yml
[feature]: https://github.com/benthompsondev/usageloop/issues/new?template=feature_request.yml
[security]: https://github.com/benthompsondev/usageloop/security/advisories/new
