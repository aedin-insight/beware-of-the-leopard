Built a dependency-free Node.js CLI that streams OpenRouter chat completions.
It accepts a quoted prompt or text piped through standard input.
The model can be selected with `--model`; the default is a current free model.
The API key is read only from `OPENROUTER_API_KEY`.
I included errors for missing input, options, credentials, network failures, and API failures.
I cut configuration files, chat history, retries, and formatting controls to keep the tool small.
I assumed Node.js 18 or newer is available for native `fetch`.
I would ask whether you prefer a particular default free model or fallback behavior.
