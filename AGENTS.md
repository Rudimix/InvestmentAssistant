# Development workflow

Follow Spec-Driven Development for significant changes to functionality, architecture, and user-visible behavior.

Before editing implementation code, read the relevant OpenSpec artifacts and create or update the proposal, requirements, design, and implementation tasks appropriate to the change. Implement against those artifacts, verify acceptance scenarios, and update task progress from actual results.

For changes to bot behavior, start the bot from the current working tree and exercise the affected path through Telegram as part of acceptance. Confirm that the bot processes the command and Telegram accepts its response. Record local test results separately from live verification.

After each completed block of changes, run the full project test suite and any applicable acceptance checks. Commit the verified block to the repository only after all tests and applicable acceptance checks pass.
