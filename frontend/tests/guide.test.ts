import assert from "node:assert/strict"
import test from "node:test"

import {guidance, type Guide} from "../src/guide.ts"
import type {Sample} from "../src/types.ts"

function demo(fields:Partial<Guide>={}): Guide {
  const sample={
    observation:{tracked:true,association:"wrist"},robot:{limited:false},
  } as Sample
  return {sample,side:"Left",phase:"Connected",online:true,locked:false,armed:false,
    stale:false,tracking:true,calibrated:false,frozen:false,notice:"",manual:false,paused:"",...fields}
}

test("the operator sees the selected hand and an explicit start and pause",()=>{
  assert.match(guidance(demo()).title,/Left/)
  assert.match(guidance(demo({armed:true})).title,/Following/)
  assert.match(guidance(demo({manual:true})).detail,/Arm/)
  const loss=guidance(demo({calibrated:true,paused:"tracking_lost"}))
  assert.match(loss.title,/lost/)
  assert.match(loss.detail,/Resume/)
})

test("stop and stale frames take priority over motion instructions",()=>{
  assert.match(guidance(demo({locked:true,stale:true})).detail,/Reset/)
  assert.match(guidance(demo({armed:true,stale:true})).title,/stalled/)
  const occupied=guidance(demo({online:false,sample:null,notice:"Other window"}))
  assert.equal(occupied.detail,"Other window")
})
