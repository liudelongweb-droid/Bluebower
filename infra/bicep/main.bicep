// BlueBower Azure 基础设施。design.md §8。
//
// 成本现实（§8.3）：全最小 SKU 常驻仍需约 $150–250/月。三条路：
//   1. Azure 免费额度撑过开发期
//   2. KEDA 缩到 0 + B 系列可突发实例（本模板走这条）
//   3. 改用 Container Apps —— 原生 scale-to-zero，便宜很多但 K8s 信号弱
//
// 部署：
//   az deployment group create -g rg-bluebower -f main.bicep -p @main.parameters.json

targetScope = 'resourceGroup'

@description('资源名前缀')
param prefix string = 'bluebower'

@description('部署区域。澳东用 australiaeast')
param location string = 'australiaeast'

@description('Postgres 管理员用户名')
param pgAdminUser string = 'bbadmin'

@description('Postgres 管理员密码')
@secure()
param pgAdminPassword string

@description('自定义域名（ingress + cert-manager 用）')
param customDomain string = ''

var uniq = uniqueString(resourceGroup().id)
var names = {
  acr: '${replace(prefix, '-', '')}${uniq}'
  aks: '${prefix}-aks'
  pg: '${prefix}-pg-${uniq}'
  redis: '${prefix}-redis-${uniq}'
  sb: '${prefix}-sb-${uniq}'
  kv: '${prefix}-kv-${uniq}'
  acs: '${prefix}-acs'
  storage: '${replace(prefix, '-', '')}st${uniq}'
  uami: '${prefix}-workload-identity'
  law: '${prefix}-logs'
}

// ════════════════════════════════════════════════ 身份：Workload Identity
// §8.4 全链路无长期密钥：GitHub Actions → Azure（OIDC）；Pod → Key Vault（联合凭据）
resource uami 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: names.uami
  location: location
}

// ════════════════════════════════════════════════ 容器镜像仓库
resource acr 'Microsoft.ContainerRegistry/registries@2023-11-01-preview' = {
  name: names.acr
  location: location
  sku: { name: 'Basic' }
  properties: {
    adminUserDisabled: true // 用 OIDC / RBAC，不用 admin 账号
  }
}

// ════════════════════════════════════════════════ 日志（App Insights 作 trace 第三 sink 备用）
resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: names.law
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

// ════════════════════════════════════════════════ AKS
resource aks 'Microsoft.ContainerService/managedClusters@2024-05-01' = {
  name: names.aks
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    dnsPrefix: prefix
    // §8.1：1–2 个 B 系列节点起步。worker 由 KEDA 缩到 0，
    // 所以常驻负载只有 api(2) + frontend(2)，两个小节点够用。
    agentPoolProfiles: [
      {
        name: 'system'
        mode: 'System'
        count: 2
        vmSize: 'Standard_B2s'
        osType: 'Linux'
        osSKU: 'AzureLinux'
        enableAutoScaling: true
        minCount: 1
        maxCount: 3
        type: 'VirtualMachineScaleSets'
      }
    ]
    // Workload Identity + OIDC issuer —— Pod → Key Vault 无 Secret 挂载
    oidcIssuerProfile: { enabled: true }
    securityProfile: {
      workloadIdentity: { enabled: true }
    }
    addonProfiles: {
      azureKeyvaultSecretsProvider: {
        enabled: true
        config: { enableSecretRotation: 'true' }
      }
      omsagent: {
        enabled: true
        config: { logAnalyticsWorkspaceResourceID: law.id }
      }
    }
    // KEDA 由 workloadAutoScalerProfile 托管安装
    workloadAutoScalerProfile: {
      keda: { enabled: true }
    }
    networkProfile: {
      networkPlugin: 'azure'
      networkPolicy: 'calico' // NetworkPolicy 需要它（§8.4 出站白名单）
      loadBalancerSku: 'standard'
    }
  }
}

// AKS 拉镜像：AcrPull 而不是 admin 凭据
resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: acr
  name: guid(acr.id, aks.id, 'AcrPull')
  properties: {
    principalId: aks.properties.identityProfile.kubeletidentity.objectId
    principalType: 'ServicePrincipal'
    // AcrPull
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      '7f951dda-4ed3-4680-a7ca-43fe172d538d'
    )
  }
}

// ════════════════════════════════════════════════ Postgres + pgvector
resource pg 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: names.pg
  location: location
  sku: {
    // §8.1：B1ms 起步，约 $12–15/月。数据量一年不到 1GB，撑得很轻松。
    name: 'Standard_B1ms'
    tier: 'Burstable'
  }
  properties: {
    version: '17'
    administratorLogin: pgAdminUser
    administratorLoginPassword: pgAdminPassword
    storage: { storageSizeGB: 32 }
    backup: { backupRetentionDays: 7, geoRedundantBackup: 'Disabled' }
    highAvailability: { mode: 'Disabled' }
    // ⚠️ 生产应关公网走 Private Endpoint（§8.4）。开发期为了能从本机跑迁移，
    // 这里留 Public + 防火墙规则；上线前改为 Delegated subnet。
    network: { publicNetworkAccess: 'Enabled' }
  }
}

// pgvector / earthdistance 需要在服务器参数里显式允许（§5.6）
resource pgExtensions 'Microsoft.DBforPostgreSQL/flexibleServers/configurations@2024-08-01' = {
  parent: pg
  name: 'azure.extensions'
  properties: {
    value: 'VECTOR,CUBE,EARTHDISTANCE,PG_STAT_STATEMENTS'
    source: 'user-override'
  }
}

resource pgDb 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: pg
  name: 'bluebower'
  properties: { charset: 'UTF8', collation: 'en_US.utf8' }
}

resource pgAllowAzure 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = {
  parent: pg
  name: 'AllowAzureServices'
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}

// ════════════════════════════════════════════════ Redis
// db=0 pub/sub（SSE 进度流）；db=1 LangGraph checkpoint（TTL 48h）
resource redis 'Microsoft.Cache/redis@2024-11-01' = {
  name: names.redis
  location: location
  properties: {
    // Basic C0 = 250MB。checkpoint 日常约 15MB（48h TTL），pub/sub 是瞬时的。
    // ⚠️ Basic 无持久化/无副本 —— 重启丢 checkpoint，可接受：
    // 损失上界是「当时在飞的那几个候选」，领域表粗粒度恢复兜住了。
    sku: { name: 'Basic', family: 'C', capacity: 0 }
    enableNonSslPort: false
    minimumTlsVersion: '1.2'
  }
}

// ════════════════════════════════════════════════ Service Bus
resource sb 'Microsoft.ServiceBus/namespaces@2024-01-01' = {
  name: names.sb
  location: location
  sku: { name: 'Basic', tier: 'Basic' }
}

resource sbQueue 'Microsoft.ServiceBus/namespaces/queues@2024-01-01' = {
  parent: sb
  name: 'bluebower-incremental'
  properties: {
    // 只有增量 lane 入队。存量重评由 SQL 查询驱动 —— 省掉第二个队列组件。
    maxDeliveryCount: 3
    lockDuration: 'PT5M' // 单候选处理时间（含 Research 墙钟 180s）的余量
    defaultMessageTimeToLive: 'P1D'
    // 去重：message_id = f"{run_id}:{listing_id}"
    requiresDuplicateDetection: false // Basic 层不支持；靠 message_id + 幂等消费
    deadLetteringOnMessageExpiration: true
  }
}

// ════════════════════════════════════════════════ Key Vault
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: names.kv
  location: location
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    softDeleteRetentionInDays: 7
    enablePurgeProtection: null
  }
}

// Pod（经 UAMI 联合凭据）读 Key Vault
resource kvReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: kv
  name: guid(kv.id, uami.id, 'KeyVaultSecretsUser')
  properties: {
    principalId: uami.properties.principalId
    principalType: 'ServicePrincipal'
    // Key Vault Secrets User
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      '4633458b-17de-408a-b874-0445c86b69e6'
    )
  }
}

// ════════════════════════════════════════════════ 邮件（ACS）
// §8.1：同订阅、同 Managed Identity，不接第三方
resource acs 'Microsoft.Communication/communicationServices@2023-04-01' = {
  name: names.acs
  location: 'global'
  properties: { dataLocation: 'Australia' }
}

// ════════════════════════════════════════════════ Blob（季度 CSV 原件、eval 产物）
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: names.storage
  location: location
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource containers 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = [
  for name in ['vic-sales-raw', 'listing-images', 'eval-artifacts']: {
    parent: blobService
    name: name
    properties: { publicAccess: 'None' }
  }
]

// ════════════════════════════════════════════════ 输出
output acrLoginServer string = acr.properties.loginServer
output aksName string = aks.name
output aksOidcIssuer string = aks.properties.oidcIssuerProfile.issuerURL
output uamiClientId string = uami.properties.clientId
output uamiPrincipalId string = uami.properties.principalId
output keyVaultName string = kv.name
output postgresFqdn string = pg.properties.fullyQualifiedDomainName
output redisHostName string = redis.properties.hostName
output serviceBusNamespace string = sb.name
output acsName string = acs.name
output storageAccount string = storage.name
output tenantId string = subscription().tenantId
output customDomainConfigured string = customDomain
