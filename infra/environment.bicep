param location string = resourceGroup().location
@description('Dedicated subnet delegated to Microsoft.App/environments with private connectivity to the model hosts.')
param subnetId string
resource environment 'Microsoft.App/managedEnvironments@2024-10-02-preview' = {
  name: 'studio-env'
  location: location
  properties: {
    publicNetworkAccess: 'Disabled'
    vnetConfiguration: { infrastructureSubnetId: subnetId, internal: true }
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
  }
}
output environmentId string = environment.id
