# Scrub-Nurse integration

This directory is a scaffold; the scrub-nurse robot controller, communication agent, and recording adapter are not implemented yet.

The planned MQTT identity is `scrub-nurse`. Its shared broker and recording defaults are in `config/scrub-nurse.example.json`; add PC-specific values in the ignored `config/scrub-nurse.local.json` when the runtime is added. Do not copy flex-endo hardware settings into this profile.

The target communication and dual-PC recording design is in [`../../communication_protocol.md`](../../communication_protocol.md). The intended architecture is to keep high-rate robot data recorded on the scrub-nurse PC and exchange commands, task transitions, health summaries, and timing events over the network.
