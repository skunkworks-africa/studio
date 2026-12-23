param principalId string
param vmName string
resource vm 'Microsoft.Compute/virtualMachines@2024-07-01' existing = { name: vmName }
var reader = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'acdd72a7-3385-48ef-bd42-f606fba81ae7')
resource grant 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: vm
  name: guid(vm.id, principalId, reader)
  properties: { principalId: principalId, principalType: 'ServicePrincipal', roleDefinitionId: reader }
}
