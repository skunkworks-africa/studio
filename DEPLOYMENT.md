# Studio deployment

Build the Dockerfile and publish its image to a registry accessible by the Container App. Supply its immutable image reference as `image`. The supplied template expects anonymous pull access to the image. For a private registry configure managed identity image pull before rollout.

Deploy `infra/environment.bicep` in the Studio resource group with a dedicated, delegated subnet that can reach the model services. Deploy `infra/main.bicep` in the same group using the environment ID. Verify Front Door Private Link regional availability before provisioning. The template creates a billable Premium profile.

Configure a single-tenant Entra web application with the callback `https://studio.skunkworks.africa/.auth/login/aad/callback`, define the user app role `Studio.Operator` and assign it to Studio operators. Supply the confidential client secret through a secure deployment parameter. The UI and API rely on the Container Apps authentication proxy. Do not expose the Node listener independently.

Set the VM resource group and subscription parameters to the target VM. Supply private Ollama origins and installed model names for both backends. A vision request uses Ollama's generate API with a base64 image. Restrict both model listeners to trusted network callers.

Review Azure deployment what-if before applying. Approve the Front Door endpoint connection on the Studio environment, publish the Front Door custom-domain verification TXT record at `_dnsauth.studio`, then publish the `studio` CNAME to the endpoint hostname once domain validation succeeds. Confirm certificate activation, sign-in, role denial, VM status and a text and vision request from the custom hostname. Retain previous DNS values for rollback.

Run local checks with `node --test test/*.test.mjs`. The test uses synthetic platform headers and local model responses. Azure sign-in, ARM access and real inference require live validation.
