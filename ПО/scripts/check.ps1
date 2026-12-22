#requires -Version 7.3
# Проверка развёрнутого стенда без изменения состояния приложения.
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
& "$PSScriptRoot/stand.ps1" status
$folder = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'KubeState'
$cfg = Join-Path $folder 'kubeconfig'
function Get-DemoResource {
    & kubectl --kubeconfig $cfg --context kind-kubestate -n kubestate-demo get @args -o json | ConvertFrom-Json
}
$sources = foreach ($worker in 'kubestate-worker','kubestate-worker2') {
    $container = docker inspect $worker | ConvertFrom-Json
    $mount = $container.Mounts | Where-Object Destination -eq '/kubestate'
    if (!$mount.RW -or !$mount.Source) { throw "Storage not mounted on $worker" }
    $mount.Source
}
if ($sources[0] -ne $sources[1]) { throw 'Different storage paths' }
$app = Get-DemoResource sts ledger
if ($app.status.readyReplicas -ne $app.spec.replicas) { throw 'Pending pods' }
foreach ($i in 0..($app.spec.replicas - 1)) {
    $pvc = Get-DemoResource pvc "data-ledger-$i"
    $pv = Get-DemoResource pv "ledger-$i"
    if ($pvc.status.phase -ne 'Bound' -or $pvc.metadata.uid -ne $pv.spec.claimRef.uid) {
        throw "Unexpected binding for ledger-$i"
    }
    & kubectl --kubeconfig $cfg --context kind-kubestate -n kubestate-demo exec "ledger-$i" -- python -c 'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8080/data", timeout=3).read().decode())'
}
& kubectl --kubeconfig $cfg --context kind-kubestate -n kubestate-demo top pods
Write-Host 'Storage, pods and metrics checked.'
