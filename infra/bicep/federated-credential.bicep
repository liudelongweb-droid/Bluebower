// Workload Identity 的联合凭据。design.md §8.4 —— **全链路无长期密钥**。
//
// 两条联合：
//   1. GitHub Actions → Azure（OIDC）        仓库零密钥，见 .github/workflows/deploy.yml
//   2. K8s ServiceAccount → UAMI（联合凭据）   Pod 读 Key Vault 无 Secret 挂载
//
// 单独一个文件是因为它依赖 main.bicep 的输出（AKS 的 OIDC issuer URL），
// 必须在 AKS 创建之后第二次部署。

param uamiName string
param aksOidcIssuerUrl string
param githubOrg string
param githubRepo string
param k8sNamespace string = 'bluebower'
param k8sServiceAccount string = 'bluebower'

resource uami 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: uamiName
}

// ① Pod → UAMI：AKS 的 ServiceAccount 换取 UAMI 令牌
resource podFederation 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = {
  parent: uami
  name: 'aks-${k8sNamespace}-${k8sServiceAccount}'
  properties: {
    issuer: aksOidcIssuerUrl
    subject: 'system:serviceaccount:${k8sNamespace}:${k8sServiceAccount}'
    audiences: ['api://AzureADTokenExchange']
  }
}

// ② GitHub Actions → UAMI：main 分支的 workflow 可 push 镜像 + 部署
resource githubMainFederation 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = {
  parent: uami
  name: 'github-main'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: 'repo:${githubOrg}/${githubRepo}:ref:refs/heads/main'
    audiences: ['api://AzureADTokenExchange']
  }
}

// ③ GitHub Actions（PR）：只跑 CI，不部署 —— 但仍需登录读 ACR 做镜像扫描
resource githubPrFederation 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = {
  parent: uami
  name: 'github-pr'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: 'repo:${githubOrg}/${githubRepo}:pull_request'
    audiences: ['api://AzureADTokenExchange']
  }
}

output uamiClientId string = uami.properties.clientId
