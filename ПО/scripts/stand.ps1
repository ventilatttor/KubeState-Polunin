#requires -Version 7.3
param(
    [ValidateSet('up', 'status', 'open', 'down')]
    [string] $Action = 'status',
    [switch] $ConfirmDelete
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$root = Split-Path $PSScriptRoot
$homeDir = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'KubeState'
$data = Join-Path $homeDir 'volumes'
$config = Join-Path $homeDir 'kubeconfig'
$marker = Join-Path $homeDir 'control-id'
$context = 'kind-kubestate'
$namespace = 'kubestate-demo'

function Invoke-DemoKubectl {
    & kubectl --kubeconfig $config --context $context @args
}

function Get-ControlID {
    & docker inspect --format '{{.Id}}' kubestate-control-plane
}

# Refuse to adopt a same-name cluster created by another project.
$clusters = @(& kind get clusters)
if ($clusters -notcontains 'kubestate') {
    if ($Action -ne 'up') { throw 'Run up first.' }
    foreach ($i in 0..3) {
        New-Item -ItemType Directory -Force (Join-Path $data "ledger-$i") | Out-Null
    }
    $worker = @{
        role = 'worker'
        labels = @{'kubestate.io/worker' = 'true'}
        extraMounts = @(@{ hostPath = $data; containerPath = '/kubestate' })
    }
    $definition = @{
        kind = 'Cluster'
        apiVersion = 'kind.x-k8s.io/v1alpha4'
        nodes = @(@{ role = 'control-plane' }, $worker, $worker)
    }
    $file = Join-Path $homeDir 'kind.json'
    $definition | ConvertTo-Json -Depth 8 | Set-Content -Encoding utf8 $file
    & kind create cluster --name kubestate --config $file --kubeconfig $config --wait 180s --image kindest/node:v1.33.1@sha256:050072256b9a903bd914c0b2866828150cb229cea0efe5892e2b644d5dd3b34f
    Get-ControlID | Set-Content $marker
}

if (!(Test-Path $marker) -or !(Test-Path $config) -or (Get-Content $marker) -ne (Get-ControlID)) {
    throw 'Unknown cluster. Refusing to proceed.'
}
# Refresh only this private kubeconfig, never the default user context.
& kind export kubeconfig --name kubestate --kubeconfig $config

switch ($Action) {
    'down' {
        if (!$ConfirmDelete) { throw 'Add -ConfirmDelete to destroy the cluster and manager DB.' }
        & kind delete cluster --name kubestate --kubeconfig $config
    }
    'status' {
        Invoke-DemoKubectl get nodes
        Invoke-DemoKubectl -n $namespace get 'pod,pvc,job,svc'
        Invoke-DemoKubectl top nodes
    }
    'open' {
        Invoke-DemoKubectl -n $namespace port-forward --address 127.0.0.1 service/manager 8000:8000
    }
    'up' {
        & docker build -t kubestate-demo:1 (Join-Path $root 'demo-workload')
        & docker build -t kubestate:3 $root
        & kind load docker-image kubestate-demo:1 kubestate:3 --name kubestate
        Invoke-DemoKubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/download/v0.7.2/components.yaml
        # The local kubelet certificate has no IP SAN. Keep this exception in kind.
        $metricsArgs = Invoke-DemoKubectl -n kube-system get deployment metrics-server -o jsonpath='{.spec.template.spec.containers[0].args}'
        if ($metricsArgs -notmatch 'kubelet-insecure-tls') {
            Invoke-DemoKubectl -n kube-system patch deployment metrics-server --type=json -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
        }
        foreach ($part in 'access','storage','ledger','manager') {
            Invoke-DemoKubectl apply -f (Join-Path $root "infra/$part.yaml")
        }
        try {
            Invoke-DemoKubectl -n kube-system rollout status deployment/metrics-server --timeout=100s
        } catch {
            # Windows Docker Desktop can resolve the registry even if the kind nodes cannot.
            $image = 'registry.k8s.io/metrics-server/metrics-server:v0.7.2'
            $archive = Join-Path $homeDir 'metrics-amd64.tar'
            & docker pull $image
            & docker image save --platform linux/amd64 -o $archive $image
            & kind load image-archive $archive --name kubestate
            Invoke-DemoKubectl -n kube-system rollout restart deployment/metrics-server
            Invoke-DemoKubectl -n kube-system rollout status deployment/metrics-server --timeout=180s
        }
        Invoke-DemoKubectl -n $namespace rollout status statefulset/ledger --timeout=180s
        Invoke-DemoKubectl -n $namespace rollout status deployment/manager --timeout=180s
        Write-Host 'Run ./scripts/stand.ps1 open and visit http://127.0.0.1:8000'
    }
}


