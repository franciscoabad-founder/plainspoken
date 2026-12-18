# AI interviews

An interview is a conversation with an AI that asks about **your own work** and ends in two things:

1. **Notes** for your personal knowledge base: summary, tasks, tools, pain points, what could be automated, open questions.
2. **A map of each process** you walked through: a flow graph with who does what, decisions, waits, approvals and rework loops, saved as JSON and as a [Mermaid](https://mermaid.js.org) diagram.

Open **Entrevistas** in the sidebar, pick Spanish or English, and answer. Type, or hold **Ctrl+Alt** to dictate into the answer box.

## How it works

- A short script (role, a typical day, what repeats, what takes the most time, one process walked step by step, what goes wrong, what needs your judgment) runs in order.
- After each answer the interviewer checks what is still missing about the current process (trigger, steps, inputs, tools, who gets it next, approval, decisions, waits, rework, timing, frequency) and asks for it. Short answers get one follow-up. "I don't understand" gets the question rephrased.
- If your model is available it adds at most one free follow-up per answer. Anything that asks for names, IDs, passwords, amounts or links, or that is not tied to what you just said, is discarded and the script continues. If the model fails, the interview continues without it.
- **Finish and generate** asks the model for the notes and the graphs. The graph is validated (one start, reachable nodes, decisions with conditions, no dangling edges); an invalid answer is sent back once with the error. Quotes are kept only when they appear word for word in your answers.

## Privacy

- Everything is stored in `data/interviews/<id>/` on your PC: `transcript.md`, `notes.md`, `processes.json`, `process-N.mmd`.
- With the local model (Ollama) nothing leaves your PC. With a cloud provider, your answers go to that provider for the follow-ups and the notes; the screen tells you which one.
- Mark any answer **sensitive** and it is never sent to the model nor written into the notes.
- Sending the notes to your own knowledge base is a button you press, to the webhook you configured (`brain_webhook_url`). Nothing is sent otherwise.

## Limits

- Text and dictation only (no screenshots, no audio upload).
- The keyword rules for "what is missing" cover Spanish and English.
- The map is as good as the model: use a capable one. Tested with Groq (about 10 s for a 13-node process).

## Origin

Adapted for personal use from the author's own interviewer for consulting engagements: same question script, keyword rules, follow-up filters, graph rules and prompts, with the company-specific parts (firms, role tracks, client console, screenshots, 45-minute clock) removed. The script and keyword rules in `app/interview/script.py` are generated from that code, so the behavior matches.
