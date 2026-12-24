# AiStudio GPU automation

GitHub Actions checks West Europe and East US hourly, using Azure OIDC rather than a stored Azure password. The workflow is independent of Codex and the desktop. It creates exactly one separate Linux `Standard_NC4as_T4_v3` worker only after quota, SKU eligibility and budget checks pass. It does not resize the existing Windows VM or change the subscription offer.

## Budget controls

- R5,000 monthly budget on the dedicated `rg-aistudio-gpu` resource group.
- R1,800 reserved for the fixed 256 GiB Standard SSD, outbound IP, capped network transfer, Key Vault and other overhead.
- Current Linux pay-as-you-go ZAR pricing checked before every allocation, with a 30% price/tax margin. No reservations or Spot assumptions.
- Runtime and monetary reservations written to Azure resource-group tags **before** starting compute. Failed starts still consume their reservation.
- Maximum 180 reserved hours per UTC month **and rolling 31 days**, so the subscription's 20th–19th billing period cannot gain a second allowance at a calendar reset; six-hour leases; one start per day. Recurring starts occur between 08:00 and 14:00 UTC. Initial deployment may start outside that window.
- A minute-by-minute guest timer uses its managed identity to **deallocate** the VM when its lease expires. GitHub independently checks expiry. OS shutdown alone is not used as a billing stop.
- New GPU work drains during the last 20 minutes of its lease. The public proxy falls back to the CPU host when the GPU is unavailable and keeps Skunky on its existing Ollama host.
- Actual cost queries fail closed; R4,000 recorded spend stops compute. Missing prices, malformed ledgers, unknown resources, failed setup and failed tests also stop deployment.
- Network egress is limited to 1 Mbit/s after setup. Azure billing is delayed; these are conservative operational controls, not an Azure contractual hard billing cap. Persistent disk/IP costs continue while compute is deallocated.

## Deployment and verification

The worker uses private VNet peering. Its outbound public IP has no allowed internet ingress, including SSH. ComfyUI binds only to loopback; the authenticated gateway is reachable only from the existing Studio private network. Azure Run Command performs setup. The VM identity can fetch one gateway secret and deallocate compute in the dedicated GPU group; it cannot administer the production Windows VM.

ComfyUI is commit-pinned; model weights are revision- and SHA256-pinned. The initial 16 GB T4 profile permits 512-pixel/3-second work at 4 or 12 FPS. Larger/longer options remain disabled until separately tested.

The proxy is staged for the isolated CI owner first. Four tests submit real jobs through the existing Azure Front Door hostname in `ops/config.json` (the `studio.skunkworks.africa` DNS alias is currently unresolved), download outputs and verify PNG/H.264, dimensions, duration, decoded frame changes and nonblank video frames. Image-to-image must differ from its reference. A fifth check requires an actual local Ollama response from Skunky. Only then is GPU routing enabled for normal AiStudio requests. A failure rolls back the proxy and deallocates the GPU, with a failure latch to prevent repeated paid attempts.

These are live **AiStudio Azure integration-path** tests. They do not automate ChatGPT user sign-in, browser interactions or D1/R2 persistence. No authentication bypass or forged user session is introduced. Generated teapot test media and detailed results are retained in GitHub artifacts for 30 days; they are not a guarantee of artistic quality.

## Status and recovery

The workflow publishes status in issue #2 and its run summary. `waiting_for_quota` is not deployment success. A verified release records `deploymentVerified=true` and its commit on Azure tags. If setup fails, an operator must investigate private Azure Run Command logs and fix the release before clearing `deploymentFailed`; do not blindly reset the cost ledger. The desktop heartbeat is paused.
