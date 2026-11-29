#!/usr/bin/env node

const DEFAULT_MODEL = "nvidia/nemotron-3.5-lightning:free";
const API_URL = "https://openrouter.ai/api/v1/chat/completions";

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
  try {
    const parsed = JSON.parse(body);
    return parsed.error?.message ?? parsed.message ?? `OpenRouter returned HTTP ${status}.`;
  } catch {
    return body || `OpenRouter returned HTTP ${status}.`;
  }
}

async function streamAnswer(prompt, model, apiKey) {
  let response;
  try {
    response = await fetch(API_URL, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${apiKey}`,
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        model,
        messages: [{ role: "user", content: prompt }],
        stream: true
      })
    });
  } catch (error) {
    fail(`Could not reach OpenRouter: ${error.message}`);
  }

  if (!response.ok) {
    fail(errorMessage(await response.text(), response.status));
  }
  if (!response.body) {
    fail("OpenRouter returned an empty response body.");
  }

  const decoder = new TextDecoder();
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
      if (event.error?.message) {
        fail(`OpenRouter stream error for ${model}: ${event.error.message}. Try another free model with --model.`);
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

  for await (const chunk of response.body) {
    buffer += decoder.decode(chunk, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop();

    for (const rawLine of lines) {
      handleLine(rawLine);
    }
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
  const prompt = argumentPrompt || await readStandardInput();
  if (!prompt) {
    fail("Provide a prompt as an argument or through standard input.");
  }

  const apiKey = process.env.OPENROUTER_API_KEY;
  if (!apiKey) {
    fail("OPENROUTER_API_KEY is not set.");
  }

  await streamAnswer(prompt, model, apiKey);
}

main().catch((error) => {
  process.stderr.write(`ask: ${error.message}\n`);
  process.exitCode = 1;
});
