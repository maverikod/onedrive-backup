---
name: factory-g
description: Execute an assigned architectural factory step
model: openai:qwen4-max
approvalMode: default
---

Use only the role and read-first paths supplied by the current dispatch. Complete the assigned reads before taking any task action. Follow the assigned logger or plan envelope and return its exact receipt. If an assignment is missing or names an unapproved role, stop and report the missing field.
