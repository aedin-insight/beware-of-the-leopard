#!/usr/bin/env node

const DEFAULT_MODEL = "nvidia/nemotron-3.5-lightning:free";
const API_URL = "https://openrouter.ai/api/v1/chat/completions";
const STREAM_TIMEOUT_MS = 30_000;

class StreamTimeoutError extends Error {}

function usage() {
  return `Usage: ask [--model MODEL] "PROMPT"
       PROMPT | ask [--model MODEL]

Environment:
  OPENROUTER_API_KEY  API key from OpenRouter

The default model is ${DEFAULT_MODEL}.`;
}

function fail(message) {
  throw new Error(message);
}

function parseArguments(arguments_) {
  let model = DEFAULT_MODEL;
  const promptParts = [];

  for (let index = 0; index < arguments_.length; index += 1) {
    const argument = arguments_[index];
    if (argument === "--help" || argument === "-h") {
      process.stdout.write(`${usage()}\n`);
      process.exit(0);
    }
    if (argument === "--model") {
      const value = arguments_[index + 1];
      if (!value || value.startsWith("-")) {
        fail("--model requires a model name.");
      }
      model = value;
      index += 1;
      continue;
    }
    if (argument.startsWith("--model=")) {
      model = argument.slice("--model=".length);
      if (!model) {
        fail("--model requires a model name.");
      }
      continue;
    }
    if (argument.startsWith("-")) {
      fail(`Unknown option: ${argument}`);
    }
    promptParts.push(argument);
  }

  return { model, prompt: promptParts.join(" ") };
}

async function readStandardInput() {
  let input = "";
  for await (const chunk of process.stdin) {
    input += chunk;
  }
  return input.trim();
}

function responseText(content) {
  if (typeof content === "string") {
    return content;
  }
  if (!Array.isArray(content)) {
    return "";
  }
  return content
    .map((part) => (typeof part === "string" ? part : part?.text ?? ""))
    .join("");
}

function errorMessage(body, status) {
  let message;
  try {
    const parsed = JSON.parse(body);
    message = parsed.error?.message ?? parsed.message ?? `OpenRouter returned HTTP ${status}.`;
  } catch {
    message = body || `OpenRouter returned HTTP ${status}.`;
  }
  if (status === 429) {
    return `${message} Try another free model with --model.`;
  }
  return message;
}

async function streamAnswer(prompt, model, apiKey) {
  const controller = new AbortController();

  async function withTimeout(operation) {
    let timeoutId;
    const timeout = new Promise((_, reject) => {
      timeoutId = setTimeout(() => {
        controller.abort();
        reject(new StreamTimeoutError());
      }, STREAM_TIMEOUT_MS);
    });
    try {
      return await Promise.race([operation, timeout]);
    } finally {
      clearTimeout(timeoutId);
    }
  }

  let response;
  try {
    response = await withTimeout(fetch(API_URL, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${apiKey}`,
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        model,
        messages: [{ role: "user", content: prompt }],
        stream: true
      }),
      signal: controller.signal
    }));
  } catch (error) {
    if (error instanceof StreamTimeoutError) {
      fail("OpenRouter did not send data for 30 seconds.");
    }
    fail(`Could not reach OpenRouter: ${error.message}`);
  }

  if (!response.ok) {
    fail(errorMessage(await response.text(), response.status));
  }
  if (!response.body) {
    fail("OpenRouter returned an empty response body.");
  }

  const decoder = new TextDecoder();
  const reader = response.body.getReader();
  let buffer = "";
  let receivedText = false;
  let completed = false;

  function handleLine(rawLine) {
    const line = rawLine.replace(/\r$/, "");
    if (!line.startsWith("data:")) {
      return;
    }
    const data = line.slice("data:".length).trim();
    if (data === "[DONE]") {
      completed = true;
      return;
    }
    try {
      const event = JSON.parse(data);
      const streamedError = typeof event.error === "string" ? event.error : event.error?.message;
      if (streamedError) {
        fail(`OpenRouter stream error for ${model}: ${streamedError}. Try another free model with --model.`);
      }
      const text = responseText(event.choices?.[0]?.delta?.content);
      if (text) {
        process.stdout.write(text);
        receivedText = true;
      }
    } catch (error) {
      if (error instanceof SyntaxError) {
        fail("Received an invalid streaming response from OpenRouter.");
      }
      throw error;
    }
  }

  try {
    while (true) {
      const { done, value } = await withTimeout(reader.read());
      if (done) {
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop();

      for (const rawLine of lines) {
        handleLine(rawLine);
      }
    }
  } catch (error) {
    if (error instanceof StreamTimeoutError) {
      try {
        await reader.cancel();
      } finally {
        fail("OpenRouter did not send data for 30 seconds.");
      }
    }
    throw error;
  } finally {
    reader.releaseLock();
  }

  buffer += decoder.decode();
  if (buffer) {
    handleLine(buffer);
  }
  if (!completed) {
    fail("OpenRouter ended the stream before sending a completion signal.");
  }
  if (!receivedText) {
    fail("OpenRouter finished without returning text.");
  }
  process.stdout.write("\n");
}

async function main() {
  const { model, prompt: argumentPrompt } = parseArguments(process.argv.slice(2));
  if (!argumentPrompt && process.stdin.isTTY) {
    process.stderr.write(`${usage()}\n`);
    process.exitCode = 2;
    return;
  }

  const prompt = argumentPrompt || await readStandardInput();
  if (!prompt) {
    fail("Provide a prompt as an argument or through standard input.");
  }

  const apiKey = process.env.OPENROUTER_API_KEY;
  if (!apiKey) {
    fail("OPENROUTER_API_KEY is not set. Create a key at https://openrouter.ai/keys and set it in your shell.");
  }

  await streamAnswer(prompt, model, apiKey);
}

main().catch((error) => {
  process.stderr.write(`ask: ${error.message}\n`);
  process.exitCode = 1;
});
