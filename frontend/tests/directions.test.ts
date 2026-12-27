import assert from "node:assert/strict"
import test from "node:test"

import {defaults, guidance, loadDirections, sameDirections, saveDirections, type Guide} from "../src/guide.ts"
import type {Sample} from "../src/types.ts"

test("both hands start with natural translation and reuse only complete boolean settings",()=>{
  let raw:string|null=null
  const local={getItem:()=>raw,setItem:(_:string,value:string)=>{raw=value}}
  Object.defineProperty(globalThis,"localStorage",{value:local,configurable:true})
  try {
    assert.deepEqual(loadDirections(),{x:false,y:false,z:false})
    for(const bad of ["bad", "null", "{}", '{"x":true,"y":1,"z":false}', '{"x":true,"y":false}']){
      raw=bad
      assert.deepEqual(loadDirections(),defaults)
    }
    for(const axis of ["x","y","z"] as const){
      const single={...defaults,[axis]:true}
      saveDirections(single)
      assert.deepEqual(loadDirections(),single)
      assert.equal(sameDirections(single,defaults),false)
    }
    saveDirections({x:true,y:false,z:true})
    assert.equal(sameDirections(loadDirections(),{x:true,y:false,z:true}),true)
    assert.equal(sameDirections(undefined,defaults),false)
    Object.defineProperty(globalThis,"localStorage",{get:()=>{throw Error("Unavailable")},configurable:true})
    assert.doesNotThrow(()=>saveDirections(defaults))
    assert.deepEqual(loadDirections(),defaults)
  } finally {
    Reflect.deleteProperty(globalThis,"localStorage")
  }
})

test("show direction change through Hold, fresh tracking, and deliberate resume",()=>{
  const sample={observation:{tracked:true},robot:{limited:false}} as Sample
  const base:Guide={sample,side:"Left",phase:"Connected",online:true,locked:false,armed:false,
    stale:false,tracking:false,calibrated:false,frozen:false,notice:"",manual:false,paused:""}
  assert.match(guidance({...base,changing:true,armed:true}).title,/Updating/)
  const changed="Y direction inverted"
  for (const tracking of [false,true]) {
    const info=guidance({...base,tracking,changed,manual:true})
    assert.match(info.title,/Hold · Y direction inverted/)
    assert.match(info.detail,/Resume here/)
  }
  assert.match(guidance({...base,changed,locked:true}).title,/Stopped/)
  assert.match(guidance({...base,changed,stale:true}).title,/stalled/)
  assert.match(guidance({...base,changed,frozen:true}).title,/Inspection/)
})
