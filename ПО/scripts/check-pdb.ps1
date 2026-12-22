#requires -Version 7.3
# Запускать после завершения cooldown при двух репликах и отключённых политиках.
$ErrorActionPreference='Stop'
$PSNativeCommandUseErrorActionPreference=$true
& "$PSScriptRoot/stand.ps1" status
$cfg=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'KubeState/kubeconfig'
function Invoke-DemoCheck {
    & kubectl --kubeconfig $cfg --context kind-kubestate -n kubestate-demo @args
}
$api='http://127.0.0.1:8000/api'
$state=Invoke-RestMethod "$api/cluster"
if ($state.mode -ne 'REAL' -or $state.busy -or $state.load -or $state.scaling.enabled -or $state.migration.enabled -or $state.ready -ne 2) {
    throw 'Expected idle stand with two replicas'
}
$pod=$state.pods[0]
$uid=Invoke-DemoCheck get pod $pod.name -o jsonpath='{.metadata.uid}'
if ($uid -ne $pod.uid) { throw 'Stand mismatch' }
$target=($state.nodes | Where-Object { $_.worker -and $_.name -ne $pod.node }).name
$name="test-pdb-$([guid]::NewGuid().ToString('N'))"
Invoke-DemoCheck create pdb $name --selector=app=ledger --min-available=2
try {
    Start-Sleep 3
    $body=@{pod=$pod.name;target=$target} | ConvertTo-Json
    $id=(Invoke-RestMethod "$api/migrations" -Method Post -ContentType application/json -Body $body).operation_id
    foreach ($i in 1..90) {
        Start-Sleep 2
        $event=Invoke-RestMethod "$api/operations/$id"
        if ($event.status -ne 'running') {break}
    }
    $event | Format-List status,error
    if ($event.error -notmatch '429') {throw 'Expected PDB 429'}
    if ((Invoke-DemoCheck get pod $pod.name -o jsonpath='{.metadata.uid}') -ne $uid) {throw 'UID changed'}
    $src=Invoke-DemoCheck get node $pod.node -o json | ConvertFrom-Json
    if ($src.spec.unschedulable -or $src.metadata.annotations.'kubestate.io/cordon') {throw 'Cordon left'}
    Write-Host 'PDB, UID and cordon OK'
} finally {
    Invoke-DemoCheck delete pdb $name
}
