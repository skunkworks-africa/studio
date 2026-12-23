param location string = resourceGroup().location
@description('Dedicated VNet-integrated workload profiles environment with public network access disabled.')
param environmentId string
@description('Pullable published Studio image including digest.')
param image string
param registryName string
resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = { name: registryName }
resource pullIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'studio-image-pull'
  location: location
}
resource pullGrant 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: registry
  name: guid(registry.id, pullIdentity.id, 'pull')
  properties: {
    principalId: pullIdentity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  }
}
param vmSubscription string
param vmResourceGroup string
param vmName string = 'swd-win-san-01'
param clientId string
@secure()
param clientSecret string
param llmOrigin string
param visionOrigin string
param llmModel string
param visionModel string
@description('Private VM gateway origin, reachable only from the Studio managed environment.')
param videoGatewayOrigin string
@secure()
param videoGatewayToken string
param hostname string = 'studio.skunkworks.africa'
var profileName = 'studio-${uniqueString(resourceGroup().id)}'
resource vm 'Microsoft.Compute/virtualMachines@2024-07-01' existing = {
  name: vmName
  scope: resourceGroup(vmSubscription, vmResourceGroup)
}
resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'studio'
  location: location
  dependsOn: [pullGrant]
  identity: { type: 'SystemAssigned, UserAssigned', userAssignedIdentities: { '${pullIdentity.id}': {} } }
  properties: {
    managedEnvironmentId: environmentId
    configuration: {
      ingress: { external: true, targetPort: 8080, allowInsecure: false }
      registries: [{ server: registry.properties.loginServer, identity: pullIdentity.id }]
      secrets: [
        { name: 'entra-secret', value: clientSecret }
        { name: 'video-gateway-token', value: videoGatewayToken }
      ]
    }
    template: {
      scale: { minReplicas: 0, maxReplicas: 2 }
      containers: [{
        name: 'studio'
        image: image
        resources: { cpu: json('0.5'), memory: '1Gi' }
        env: [
          { name: 'VM_ID', value: vm.id }
          { name: 'STUDIO_ORIGIN', value: 'https://${hostname}' }
          { name: 'LLM_ORIGIN', value: llmOrigin }
          { name: 'VISION_ORIGIN', value: visionOrigin }
          { name: 'LLM_MODEL', value: llmModel }
          { name: 'VISION_MODEL', value: visionModel }
          { name: 'VIDEO_GATEWAY_URL', value: videoGatewayOrigin }
          { name: 'VIDEO_GATEWAY_TOKEN', secretRef: 'video-gateway-token' }
        ]
      }]
    }
  }
}
resource auth 'Microsoft.App/containerApps/authConfigs@2024-03-01' = {
  parent: app
  name: 'current'
  properties: {
    platform: { enabled: true }
    globalValidation: { unauthenticatedClientAction: 'RedirectToLoginPage', redirectToProvider: 'aad', excludedPaths: ['/health', '/gateway/*'] }
    httpSettings: { requireHttps: true, forwardProxy: { convention: 'Standard' } }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: { clientId: clientId, clientSecretSettingName: 'entra-secret', openIdIssuer: 'https://login.microsoftonline.com/${tenant().tenantId}/v2.0' }
      }
    }
  }
}
module access 'vm-access.bicep' = {
  name: 'studio-vm-access'
  scope: resourceGroup(vmSubscription, vmResourceGroup)
  params: { principalId: app.identity.principalId, vmName: vmName }
}
resource afd 'Microsoft.Cdn/profiles@2024-02-01' = {
  name: profileName
  location: 'global'
  sku: { name: 'Premium_AzureFrontDoor' }
  properties: { originResponseTimeoutSeconds: 120 }
}
resource endpoint 'Microsoft.Cdn/profiles/afdEndpoints@2024-02-01' = {
  parent: afd
  name: profileName
  location: 'global'
  properties: { enabledState: 'Enabled' }
}
resource domain 'Microsoft.Cdn/profiles/customDomains@2024-02-01' = {
  parent: afd
  name: 'studio-domain'
  properties: { hostName: hostname, tlsSettings: { certificateType: 'ManagedCertificate', minimumTlsVersion: 'TLS12' } }
}
resource group 'Microsoft.Cdn/profiles/originGroups@2024-02-01' = {
  parent: afd
  name: 'studio'
  properties: {
    loadBalancingSettings: { sampleSize: 4, successfulSamplesRequired: 3 }
    healthProbeSettings: { probePath: '/health', probeRequestType: 'GET', probeProtocol: 'Https', probeIntervalInSeconds: 60 }
  }
}
resource origin 'Microsoft.Cdn/profiles/originGroups/origins@2024-02-01' = {
  parent: group
  name: 'studio'
  properties: {
    hostName: app.properties.configuration.ingress.fqdn
    originHostHeader: app.properties.configuration.ingress.fqdn
    enforceCertificateNameCheck: true
    httpsPort: 443
    priority: 1
    weight: 1000
    sharedPrivateLinkResource: {
      privateLink: { id: environmentId }
      groupId: 'managedEnvironments'
      privateLinkLocation: location
      requestMessage: 'Studio Front Door origin'
    }
  }
}
resource route 'Microsoft.Cdn/profiles/afdEndpoints/routes@2024-02-01' = {
  parent: endpoint
  name: 'studio'
  dependsOn: [origin, auth]
  properties: {
    originGroup: { id: group.id }
    customDomains: [{ id: domain.id }]
    patternsToMatch: ['/*']
    supportedProtocols: ['Http', 'Https']
    forwardingProtocol: 'HttpsOnly'
    httpsRedirect: 'Enabled'
    linkToDefaultDomain: 'Disabled'
  }
}
output dnsTarget string = endpoint.properties.hostName
output validationToken string = domain.properties.validationProperties.validationToken

