#
# deploy-kind.ps1
# End-to-end local Kind deployment script for durag on Windows.
# Compatible with Windows PowerShell 5.1 and PowerShell 7.
#
# Usage:
#   .\scripts\deploy-kind.ps1
#   .\scripts\deploy-kind.ps1 -WithIngress -BuildImage
#   .\scripts\deploy-kind.ps1 -SkipBootstrap -DryRun
#   .\scripts\deploy-kind.ps1 -SecretsFile .\charts\durag\secrets.yaml
#
[CmdletBinding()]
param(
    [string]$ClusterName = $(if ($env:CLUSTER_NAME) { $env:CLUSTER_NAME } else { 'durag-local' }),
    [string]$Namespace = $(if ($env:DURAG_NAMESPACE) { $env:DURAG_NAMESPACE } else { 'durag' }),
    [string]$ReleaseName = $(if ($env:DURAG_RELEASE) { $env:DURAG_RELEASE } else { 'durag' }),
    [string]$ValuesFile = '',
    [string]$SecretsFile = '',
    [ValidateRange(1, 65535)]
    [int]$HttpPort = $(if ($env:HTTP_PORT) { [int]$env:HTTP_PORT } else { 8088 }),
    [ValidateRange(1, 65535)]
    [int]$HttpsPort = $(if ($env:HTTPS_PORT) { [int]$env:HTTPS_PORT } else { 8443 }),
    [string]$ImageTag = $(if ($env:DURAG_IMAGE_TAG) { $env:DURAG_IMAGE_TAG } else { '1.0.1' }),
    [string]$Timeout = '15m',
    [switch]$WithIngress,
    [switch]$SkipBootstrap,
    [switch]$BuildImage,
    [switch]$UpdateDependencies,
    [switch]$SkipVerify,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$ChartDir = Join-Path $RepoRoot 'charts\durag'
$BootstrapScript = Join-Path $RepoRoot 'day-0\bootstrap.ps1'

if (-not $ValuesFile) {
    $ValuesFile = Join-Path $ChartDir 'values-local.yaml'
}

$RegistryPort = if ($env:REG_PORT) { [int]$env:REG_PORT } else { 5001 }
if ($RegistryPort -lt 1 -or $RegistryPort -gt 65535) {
    throw "REG_PORT must be between 1 and 65535; received $RegistryPort."
}

$BinDir = Join-Path $HOME '.local\bin'
if (($env:PATH -split ';') -notcontains $BinDir) {
    $env:PATH = "$BinDir;$env:PATH"
}

function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,
        [string[]]$Arguments = @(),
        [string]$ErrorMessage = "Command failed: $FilePath"
    )

    $PreviousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $FilePath @Arguments
        $ExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $PreviousErrorActionPreference
    }

    if ($ExitCode -ne 0) {
        throw "$ErrorMessage (exit code $ExitCode)."
    }
}

Write-Host '=========================================================='
Write-Host '    durag: Windows Local Kind Deployment                  '
Write-Host "    Cluster:    $ClusterName (context: kind-$ClusterName)"
Write-Host "    Release:    $ReleaseName (namespace: $Namespace)"
Write-Host "    Chart:      $ChartDir"
Write-Host "    Values:     $ValuesFile"
if ($SecretsFile) {
    Write-Host "    Secrets:    $SecretsFile"
}
if ($DryRun) {
    Write-Host '    Mode:       SERVER DRY-RUN'
}
Write-Host '=========================================================='

if (-not (Test-Path -LiteralPath $ChartDir)) {
    throw "Helm chart directory not found: $ChartDir"
}
if (-not (Test-Path -LiteralPath $ValuesFile)) {
    throw "Values file not found: $ValuesFile"
}
if ($SecretsFile -and -not (Test-Path -LiteralPath $SecretsFile)) {
    throw "Secrets file not found: $SecretsFile"
}

# 1. Bootstrap local Kind cluster and registry (unless skipped)
if (-not $SkipBootstrap) {
    if (-not (Test-Path -LiteralPath $BootstrapScript)) {
        throw "Bootstrap script not found: $BootstrapScript"
    }
    Write-Host '[*] Step 1/5: Bootstrapping Kind cluster and local registry...'
    $BootstrapArgs = @{
        Name      = $ClusterName
        HttpPort  = $HttpPort
        HttpsPort = $HttpsPort
    }
    if ($WithIngress) {
        $BootstrapArgs['WithIngress'] = $true
    }
    & $BootstrapScript @BootstrapArgs
} else {
    Write-Host '[*] Step 1/5: Skipping cluster bootstrap (-SkipBootstrap).'
}

# Verify required CLIs are present
foreach ($Tool in @('kubectl', 'helm')) {
    if (-not (Get-Command $Tool -ErrorAction SilentlyContinue)) {
        throw "Required CLI '$Tool' was not found in PATH. Run .\day-0\install-prereqs.ps1 first."
    }
}

# Ensure active kubectl context targets the Kind cluster
$TargetContext = "kind-$ClusterName"
Write-Host "[*] Switching kubectl context to '$TargetContext'..."
Invoke-Native -FilePath 'kubectl' -Arguments @('config', 'use-context', $TargetContext) -ErrorMessage "Failed to switch kubectl context to '$TargetContext'. Is cluster '$ClusterName' running?"

# 2. Optional: Build and push durag container image to local registry
if ($BuildImage) {
    if (-not (Get-Command 'docker' -ErrorAction SilentlyContinue)) {
        throw "Docker CLI not found in PATH; required when -BuildImage is set."
    }
    $ImageRef = "localhost:${RegistryPort}/durag:${ImageTag}"
    Write-Host "[*] Step 2/5: Building and pushing '$ImageRef' to local registry..."
    Invoke-Native -FilePath 'docker' -Arguments @('build', '-t', $ImageRef, $RepoRoot) -ErrorMessage "Docker build failed for $ImageRef"
    Invoke-Native -FilePath 'docker' -Arguments @('push', $ImageRef) -ErrorMessage "Docker push failed for $ImageRef"
    Write-Host "[+] Pushed $ImageRef"

    $UiDir = Join-Path $RepoRoot 'ui'
    if (Test-Path -LiteralPath (Join-Path $UiDir 'Dockerfile')) {
        $UiImageRef = "localhost:${RegistryPort}/durag-ui:${ImageTag}"
        Write-Host "[*] Step 2/5: Building and pushing '$UiImageRef' to local registry..."
        Invoke-Native -FilePath 'docker' -Arguments @('build', '-t', $UiImageRef, $UiDir) -ErrorMessage "Docker build failed for $UiImageRef"
        Invoke-Native -FilePath 'docker' -Arguments @('push', $UiImageRef) -ErrorMessage "Docker push failed for $UiImageRef"
        Write-Host "[+] Pushed $UiImageRef"
    }
} else {
    Write-Host '[*] Step 2/5: Skipping local container image build (pass -BuildImage to build and push).'
}

# 3. Ensure Helm repositories and subchart dependencies are built
Write-Host '[*] Step 3/5: Ensuring Helm subchart dependencies...'
$SubchartsDir = Join-Path $ChartDir 'charts'
$ChartLockFile = Join-Path $ChartDir 'Chart.lock'
$HasSubchartArchives = $false
if (Test-Path -LiteralPath $SubchartsDir) {
    $Archives = Get-ChildItem -LiteralPath $SubchartsDir -Filter '*.tgz' -ErrorAction SilentlyContinue
    if ($Archives) {
        $HasSubchartArchives = $true
    }
}

if ($UpdateDependencies -or -not $HasSubchartArchives) {
    Invoke-Native -FilePath 'helm' -Arguments @('repo', 'add', 'minio', 'https://charts.min.io/', '--force-update') -ErrorMessage 'Failed to add minio Helm repository'
    Invoke-Native -FilePath 'helm' -Arguments @('repo', 'add', 'bitnami', 'https://charts.bitnami.com/bitnami', '--force-update') -ErrorMessage 'Failed to add bitnami Helm repository'
    Invoke-Native -FilePath 'helm' -Arguments @('repo', 'add', 'nats', 'https://nats-io.github.io/k8s/helm/charts/', '--force-update') -ErrorMessage 'Failed to add nats Helm repository'
    if (Test-Path -LiteralPath $ChartLockFile) {
        Invoke-Native -FilePath 'helm' -Arguments @('dependency', 'build', $ChartDir) -ErrorMessage 'Failed to build Helm chart dependencies'
    } else {
        Invoke-Native -FilePath 'helm' -Arguments @('dependency', 'update', $ChartDir) -ErrorMessage 'Failed to update Helm chart dependencies'
    }
} else {
    Write-Host '[+] Subchart archives already present in charts/durag/charts (pass -UpdateDependencies to refresh).'
}

# 4. Lint Helm chart before deployment
Write-Host '[*] Step 4/5: Linting Helm chart...'
Invoke-Native -FilePath 'helm' -Arguments @('lint', $ChartDir, '-f', $ValuesFile) -ErrorMessage 'Helm chart lint failed'

# 5. Deploy / upgrade Helm release
Write-Host "[*] Step 5/5: Deploying Helm release '$ReleaseName' to namespace '$Namespace'..."
$HelmArgs = @()
if ($SecretsFile) {
    $HelmArgs += 'secrets'
}
$HelmArgs += @(
    'upgrade', '--install', $ReleaseName, $ChartDir,
    '--namespace', $Namespace,
    '--create-namespace',
    '-f', $ValuesFile
)
if ($SecretsFile) {
    $HelmArgs += @('-f', $SecretsFile)
}
if ($DryRun) {
    $HelmArgs += '--dry-run=server'
} else {
    $HelmArgs += @('--wait', '--timeout', $Timeout)
}

Invoke-Native -FilePath 'helm' -Arguments $HelmArgs -ErrorMessage "Helm deployment failed for release '$ReleaseName'"

if ($DryRun) {
    Write-Host ''
    Write-Host '[+] Server dry-run completed successfully. No cluster resources were modified.'
    return
}

# Post-deploy verification
if (-not $SkipVerify) {
    Write-Host ''
    Write-Host '=========================================================='
    Write-Host '    Verifying Deployed Resources                          '
    Write-Host '=========================================================='

    Invoke-Native -FilePath 'helm' -Arguments @('status', $ReleaseName, '-n', $Namespace) -ErrorMessage 'Failed to query Helm release status'
    Write-Host ''
    Invoke-Native -FilePath 'kubectl' -Arguments @('get', 'pods,pvc,svc,resourcequota', '-n', $Namespace, '-o', 'wide') -ErrorMessage 'Failed to inspect deployed resources'

    # Verify MinIO readiness if deployed
    $PreviousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $MinioPodRaw = & kubectl get pod -n $Namespace -l 'app=minio' -o 'jsonpath={.items[0].metadata.name}' 2>$null
        $MinioQueryExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $PreviousErrorActionPreference
    }
    $MinioPod = ($MinioPodRaw | Out-String).Trim()
    if ($MinioQueryExitCode -eq 0 -and -not [string]::IsNullOrWhiteSpace($MinioPod)) {
        Write-Host ''
        Write-Host "[*] Checking MinIO readiness on pod '$MinioPod'..."
        Invoke-Native -FilePath 'kubectl' -Arguments @('exec', '-n', $Namespace, $MinioPod, '--', '/bin/sh', '-c', 'curl -fsS http://127.0.0.1:9000/minio/health/ready') -ErrorMessage 'MinIO readiness check failed'
        Write-Host '[+] MinIO is healthy and ready.'
    }

    # Verify PostgreSQL pgvector extension if deployed
    $PreviousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $PgPodRaw = & kubectl get pod -n $Namespace -l 'app.kubernetes.io/name=postgresql,app.kubernetes.io/component=primary' -o 'jsonpath={.items[0].metadata.name}' 2>$null
        $PgQueryExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $PreviousErrorActionPreference
    }
    $PgPod = ($PgPodRaw | Out-String).Trim()
    if ($PgQueryExitCode -eq 0 -and -not [string]::IsNullOrWhiteSpace($PgPod)) {
        Write-Host ''
        Write-Host "[*] Checking PostgreSQL pgvector extension on pod '$PgPod'..."
        $PgVerifyScript = @'
set -e
export PGPASSWORD="$(cat /opt/bitnami/postgresql/secrets/postgres-password)"
psql -v ON_ERROR_STOP=1 -U postgres -d "${POSTGRES_DATABASE:-durag}" -c "\dx vector" -c "SELECT '[1,2,3]'::vector <-> '[4,5,6]'::vector AS l2_distance;"
'@
        $PgVerifyScript = $PgVerifyScript -replace "`r`n", "`n"
        $PreviousErrorActionPreference = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $PgVerifyScript | & kubectl exec -i -n $Namespace $PgPod -- /bin/sh
            $PgVerifyExitCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $PreviousErrorActionPreference
        }
        if ($PgVerifyExitCode -ne 0) {
            throw "PostgreSQL pgvector verification failed (exit code $PgVerifyExitCode)."
        }
        Write-Host '[+] PostgreSQL with pgvector is healthy and ready.'
    }
}

Write-Host ''
Write-Host '=========================================================='
Write-Host '    durag Kind Deployment Completed Successfully!         '
Write-Host '=========================================================='
Write-Host "    Context:   $TargetContext"
Write-Host "    Namespace: $Namespace"
Write-Host "    Release:   $ReleaseName"
Write-Host ''
Write-Host 'Useful port-forward commands:'
Write-Host "  Web UI:        kubectl port-forward -n $Namespace svc/${ReleaseName}-ui 3000:3000"
Write-Host "  MinIO Console: kubectl port-forward -n $Namespace svc/${ReleaseName}-minio-console 9001:9001"
Write-Host "  MinIO S3 API:  kubectl port-forward -n $Namespace svc/${ReleaseName}-minio 9000:9000"
Write-Host "  PostgreSQL:    kubectl port-forward -n $Namespace svc/${ReleaseName}-postgresql 5432:5432"
