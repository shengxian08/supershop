import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { catalogApplied, catalogBefore, catalogDate, catalogDraft, catalogPending, catalogPhoto, catalogProductId, catalogProposalId, catalogPublished, catalogPublishEvent, catalogRunId, catalogSessionId, catalogTraceId } from './catalogProposalFixtures'

afterEach(()=>{vi.unstubAllGlobals();window.history.replaceState(null,'','/app');document.body.style.overflow=''})

function fixtures({restore=false,published=false,draft=false,olderSource=false,otherRevision=false,failPublish=false,holdPublish=false,holdProposal=false,taskSnapshot=false,unrelatedTurn=false,publicBeforePrice=12900,workingBeforePrice=12900,realWorkflow=false,mixedWorkflow=false}={}) {
  let sent=restore, applied=draft||published, isPublished=published, requestId='18000000-0000-4000-8000-000000000001'
  let revoked=false,pauseAccess=false,forbidden=false,pauseProposal=holdProposal
  const accessReads:(()=>void)[]=[]
  const reads:string[]=[]
  const getReads:Record<string,number>={}
  let storefrontOverride:typeof catalogPublished|null=null
  const writes: {path:string;body:Record<string,unknown>}[]=[], deferred: (()=>void)[]=[], publication: (()=>void)[]=[]
  const pending={...catalogPending,before:{...catalogBefore,price_minor:workingBeforePrice,has_unpublished_changes:workingBeforePrice!==publicBeforePrice},published_before:{...catalogPending.published_before!,price_minor:publicBeforePrice}}
  const proposal=()=>applied?{...pending,...catalogApplied,before:pending.before,published_before:pending.published_before}:pending
  const product=()=>isPublished?catalogPublished:applied?catalogDraft:catalogBefore
  const json=(value:unknown,status=200)=>new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}})
  const workflowId='21000000-0000-4000-8000-000000000001'
  const workflow={version:1,id:workflowId,title:'核对原商品提案并确认',status:'needs_confirmation',task_mode:'merchant_ops',choices:[],summary:'原任务等待确认',clarification:'请回答是后继续',steps:[{id:'save-draft',kind:'catalog_change',title:'保存商品草稿修改',status:'needs_confirmation',missing_fields:[],target:{kind:'product',id:catalogProductId,label:catalogDraft.name},proposal:{kind:'catalog',proposal_id:catalogProposalId}},...(mixedWorkflow?[{id:'dispatch-other',kind:'dispatch',title:'另一项发货仍待确认',status:'needs_confirmation',missing_fields:[],proposal:{kind:'dispatch',proposal_id:'22000000-0000-4000-8000-000000000001'}}]:[])]}
  const snapshot=()=>({session_id:catalogSessionId,run_id:catalogRunId,trace_id:catalogTraceId,client_request_id:requestId,status:'succeeded',started_at:catalogDate,completed_at:catalogDate,model_step_count:1,tool_call_count:1,failure_category:null,stage:'succeeded',progress_sequence:1,tool_name:null,cancel_requested:false,usage:null,...(realWorkflow?{workflow}:{})})
  const presentation=taskSnapshot?{version:1,blocks:[{kind:'agent_task',data:{task_mode:'merchant_ops',outcome:'needs_confirmation',facts:[],constraints:{},constraint_origin:'model_interpretation',free_text_support:'unverified',issues:['independent_confirmation_required','free_text_unverified'],subtasks:[],draft:'旧的商品内容草稿',summary:'是否需要确认：是。提案等待确认。',clarification_fields:['selection']}}],truncated:false}:undefined
  const success={status:'success',session_id:catalogSessionId,run_id:catalogRunId,trace_id:catalogTraceId,answer:'提案已保存，请核对修改内容。',model_steps:1,tool_calls:1,replayed:false,presentation}
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async(input,init)=>{
    const url=new URL(String(input),window.location.origin),path=url.pathname
    if(init?.method && !['GET','HEAD'].includes(init.method)) {
      const body=JSON.parse(String(init.body||'{}')) as Record<string,unknown>;writes.push({path,body})
      if(path==='/agent/requests'){sent=true;requestId=String(body.client_request_id);return json(snapshot())}
      if(path===`/commerce/proposals/${catalogProposalId}/confirm`){applied=true;return json(proposal())}
      if(path===`/commerce/products/${catalogProductId}/publish`){
        if(failPublish)return json({error:{code:'PRODUCT_STORAGE_UNAVAILABLE'}},503)
        const done=()=>{isPublished=true;return json({product:otherRevision?{...catalogPublished,version:10,draft_revision:6,published_revision:6}:catalogPublished,operation:'publish',client_request_id:body.client_request_id,replayed:false})}
        return holdPublish?new Promise<Response>(resolve=>publication.push(()=>resolve(done()))):done()
      }
      throw new Error(`unexpected mutation ${path}`)
    }
    getReads[path]=(getReads[path]??0)+1
    // Bound a broken UI loop so the regression reports excess reads instead of
    // making the test runner spin forever on immediately resolved fake fetches.
    if(realWorkflow && getReads[path]>12 && (path.includes('/proposals')||path.includes('/workflows/')||path.endsWith('/audit')))return new Promise<Response>(()=>{})
    if(path==='/auth/session')return json({authenticated:true,login_available:true,tenant_id:catalogProductId,customer_id:catalogProductId,subject:'synthetic-catalog-flow',csrf_token:'c'.repeat(43),expires_at:new Date(Date.now()+3600000).toISOString()})
    if(path==='/commerce/access')return forbidden?json({error:{code:'FORBIDDEN'}},403):pauseAccess?new Promise<Response>(resolve=>accessReads.push(()=>resolve(json({role:revoked?null:'catalog_manager'})))):json({role:revoked?null:'catalog_manager'})
    if(path==='/demo/meta')return json({model_provider:'deterministic'})
    if(path==='/agent/sessions')return json({sessions:sent?[{session_id:catalogSessionId,status:'active',created_at:catalogDate,updated_at:catalogDate,last_activity_at:catalogDate,version:1,title:'本次商品修改'}]:[],has_more:false,next_cursor:null})
    if(path.endsWith('/turns')){
      reads.push(path+url.search)
      if(olderSource&&!url.searchParams.has('cursor'))return json({turns:[{run_id:'19000000-0000-4000-8000-000000000001',completed_at:catalogDate,messages:[{role:'user',content:'另外一轮问题'},{role:'assistant',content:'较新的普通回复'}]}],has_more:true,next_cursor:'older-page'})
      return json({turns:sent?[{run_id:catalogRunId,completed_at:catalogDate,messages:[{role:'user',content:'把耳机价格改为329元，准备商品修改提案。'},{role:'assistant',content:success.answer}],presentation},...(unrelatedTurn?[{run_id:'19000000-0000-4000-8000-000000000002',completed_at:catalogDate,messages:[{role:'user',content:'另一份尚未确认的提案'},{role:'assistant',content:'另一轮提案等待确认'}],presentation}]:[])]:[],has_more:false,next_cursor:null})
    }
    if(path.endsWith('/runs'))return json({runs:realWorkflow&&sent?[snapshot()]:[],has_more:false,next_offset:null})
    if(realWorkflow&&path===`/agent/workflows/${workflowId}`)return json(workflow)
    if(path.startsWith('/agent/requests/'))return json(path.endsWith('/result')?success:snapshot())
    if(path===`/commerce/agent-runs/${catalogRunId}/proposals`)return json({version:1,run_id:catalogRunId,access_role:'catalog_manager',items:[{kind:'catalog',proposal_id:catalogProposalId,status:proposal().status,created_at:catalogDate,expires_at:catalogPending.expires_at}],has_more:false,next_cursor:null})
    if(path.startsWith('/commerce/agent-runs/'))return json({version:1,run_id:path.split('/')[3],access_role:'catalog_manager',items:[],has_more:false,next_cursor:null})
    if(path===`/commerce/proposals/${catalogProposalId}`)return pauseProposal?new Promise<Response>(resolve=>{deferred.push(()=>resolve(json(proposal())))}):json(proposal())
    if(path==='/commerce/proposals')return json({items:sent?[proposal()]:[]})
    if(path==='/commerce/products')return json({items:[product()],has_more:false,next_cursor:null})
    if(path===`/commerce/products/${catalogProductId}`)return json(product())
    if(path===`/commerce/products/${catalogProductId}/audit`)return json({items:isPublished?[catalogPublishEvent]:[],has_more:false,next_cursor:null})
    if(path===`/storefront/products/${catalogProductId}`){reads.push(path);return json(storefrontOverride??(isPublished?catalogPublished:catalogBefore))}
    if(path.startsWith('/commerce/inventory/'))return path.endsWith('/events')?json({items:[]}):json({product_id:catalogProductId,on_hand:8,reserved:0,available:8,version:1})
    if(path==='/commerce/merchant/overview')return json({version:1,snapshot_at:catalogDate,buckets:['payment_review','aftersale_requested','return_in_transit','refund_review','bill_attention'].map(kind=>({kind,count:0,capped:false}))})
    if(path==='/commerce/merchant/notifications')return json({items:[],unread_count:0,pending_dispatch_count:0,has_more:false,next_cursor:null})
    if(path==='/commerce/cart-proposals/expired-summary')return json({expired_count:0,cutoff:catalogDate})
    return json({items:[],has_more:false,next_cursor:null})
  }))
  window.history.replaceState(null,'',`/demo/app${restore?`?session=${catalogSessionId}`:''}#agent`)
  return {writes,reads,getReads,workflowId,setStorefront:(fields:Partial<typeof catalogPublished>)=>{storefrontOverride={...catalogPublished,...fields}},pauseProposalReads:()=>{pauseProposal=true},releaseProposal:()=>{pauseProposal=false;for(const done of deferred)done()},pendingReads:()=>deferred.length,releasePublish:()=>{for(const done of publication)done()},revoke:()=>{revoked=true},deny403:()=>{forbidden=true},grant:()=>{revoked=false;forbidden=false},pauseAccess:()=>{pauseAccess=true},releaseAccess:()=>{pauseAccess=false;for(const done of accessReads)done()}}
}

async function start() {
  const {CommerceApp}=await import('./CommerceApp'),user=userEvent.setup()
  render(<CommerceApp />)
  await user.type(await screen.findByRole('textbox',{name:'消息'}),'把耳机价格改为329元，准备商品修改提案。')
  await user.click(screen.getByRole('button',{name:'发送消息'}))
  return user
}

it('automatically returns from successful publication to its original chat and focuses the success reply',async()=>{
  const data=fixtures(), user=await start()
  const processing=await screen.findByRole('dialog',{name:'正在执行商品提案'})
  expect(within(processing).getByRole('img',{name:catalogPhoto.alt})).toBeVisible()
  expect(data.writes.map(w=>w.path)).toEqual(['/agent/requests'])
  const page=await screen.findByRole('main',{name:'商品提案页面'},{timeout:4000})
  expect(window.location.hash).toBe('#catalog-proposals')
  await user.click(await within(page).findByRole('button',{name:'确认执行：保存草稿修改'}))
  const choice=await screen.findByRole('dialog',{name:'商品提案执行成功'})
  const edit=within(choice).getByRole('button',{name:'是'})
  expect(screen.queryByRole('article',{name:'商品修改结果'})).not.toBeInTheDocument()
  await user.click(edit)
  const editor=await screen.findByRole('region',{name:'商品编辑'})
  expect(await within(editor).findByDisplayValue(catalogDraft.name)).toBeVisible()
  await user.click(within(editor).getByRole('button',{name:'发布修改'}))
  const reply=await screen.findByRole('article',{name:'商品修改结果'},{timeout:3500})
  expect(window.location.hash).toBe('#agent')
  expect(new URLSearchParams(window.location.search).get('session')).toBe(catalogSessionId)
  await waitFor(()=>expect(reply).toHaveFocus())
  expect(reply).toHaveTextContent('提案确认完成，商品价格修改成功');expect(reply).toHaveTextContent(catalogDraft.name)
  const viewProduct=screen.getByRole('button',{name:'查看商品'})
  await user.click(viewProduct)
  const detail=await screen.findByRole('dialog',{name:catalogDraft.name})
  expect(within(detail).getByText('CNY 329.00')).toBeVisible()
  expect(window.location.hash).toBe('#agent')
  expect(screen.queryByRole('main',{name:'商品提案页面'})).not.toBeInTheDocument()
  await user.click(within(detail).getByRole('button',{name:'关闭详情'}))
  await waitFor(()=>expect(viewProduct).toHaveFocus())
  expect(data.writes.map(w=>w.path)).toEqual(['/agent/requests',`/commerce/proposals/${catalogProposalId}/confirm`,`/commerce/products/${catalogProductId}/publish`])
  expect(screen.queryByRole('dialog',{name:'正在执行商品提案'})).not.toBeInTheDocument()
},15000)

it('restores the published product action and fetches the latest storefront detail on every open without leaving the chat',async()=>{
  const data=fixtures({restore:true,published:true}),{CommerceApp}=await import('./CommerceApp'),user=userEvent.setup()
  render(<CommerceApp />)
  const viewProduct=await screen.findByRole('button',{name:'查看商品'})
  data.setStorefront({name:'再次发布后的最新耳机',description:'重新读取的商城说明',price_minor:45900})
  await user.click(viewProduct)
  const first=await screen.findByRole('dialog',{name:'再次发布后的最新耳机'})
  expect(within(first).getByText('CNY 459.00')).toBeVisible()
  expect(within(first).getByText('重新读取的商城说明')).toBeVisible()
  expect(window.location.hash).toBe('#agent')
  await user.click(within(first).getByRole('button',{name:'关闭详情'}))
  await waitFor(()=>expect(viewProduct).toHaveFocus())
  data.setStorefront({description:'第二次打开时更新的说明',price_minor:47900})
  await user.click(viewProduct)
  const second=await screen.findByRole('dialog',{name:catalogDraft.name})
  expect(within(second).getByText('CNY 479.00')).toBeVisible()
  expect(within(second).getByText('第二次打开时更新的说明')).toBeVisible()
  expect(data.reads.filter(path=>path===`/storefront/products/${catalogProductId}`)).toHaveLength(2)
  expect(data.writes).toHaveLength(0)
  expect(screen.queryByRole('main',{name:'商品提案页面'})).not.toBeInTheDocument()
})

it('restores a published result from the original owned audit without a handoff or a new query, and keeps it out of a new chat',async()=>{
  const data=fixtures({restore:true,published:true}),{CommerceApp}=await import('./CommerceApp'),user=userEvent.setup()
  render(<CommerceApp />)
  expect(await screen.findByRole('article',{name:'商品修改结果'},{timeout:3500})).toHaveTextContent('提案确认完成，商品价格修改成功')
  expect(screen.queryByText('提案已保存，请核对修改内容。')).not.toBeInTheDocument()
  expect(data.writes).toHaveLength(0)
  expect(screen.queryByRole('dialog',{name:'正在执行商品提案'})).not.toBeInTheDocument()
  await user.click(screen.getByRole('button',{name:'新建会话'}))
  await waitFor(()=>expect(screen.queryByRole('article',{name:'商品修改结果'})).not.toBeInTheDocument())
  expect(data.writes).toHaveLength(0)
})

it('keeps an unknown publication unconfirmed in the corresponding conversation',async()=>{
  const data=fixtures({failPublish:true}),user=await start()
  const processing=await screen.findByRole('dialog',{name:'正在执行商品提案'})
  await user.click(within(processing).getByRole('button',{name:'立即查看商品提案'}))
  const page=await screen.findByRole('main',{name:'商品提案页面'})
  await user.click(await within(page).findByRole('button',{name:'确认执行：保存草稿修改'}))
  await user.click(within(await screen.findByRole('dialog',{name:'商品提案执行成功'})).getByRole('button',{name:'是'}))
  const editor=await screen.findByRole('region',{name:'商品编辑'})
  await user.click(await within(editor).findByRole('button',{name:'发布修改'}))
  await within(editor).findByRole('alert')
  expect(window.location.hash).toBe('#merchant')
  expect(editor).toBeVisible()
  await user.click(screen.getByRole('button',{name:'Agent'}))
  const pendingReply=await screen.findByRole('article',{name:'商品修改结果'})
  expect(pendingReply).toHaveTextContent('提案确认完成，待前往发布页发布')
  expect(pendingReply).not.toHaveTextContent('商品价格修改成功')
  expect(data.writes.filter(w=>w.path.endsWith('/publish'))).toHaveLength(1)
},15000)

it('waits for a successful receipt, restores the proposal source after a new chat was selected, and focuses its audited reply',async()=>{
  const data=fixtures({restore:true,draft:true,holdPublish:true}),{CommerceApp}=await import('./CommerceApp'),user=userEvent.setup()
  render(<CommerceApp />)
  const summary=await screen.findByRole('region',{name:'商品价格调整方案'})
  await user.click(within(summary).getByRole('button',{name:'查看详情'}))
  const page=await screen.findByRole('main',{name:'商品提案页面'})
  await user.click(await within(page).findByRole('button',{name:'前往发布修改'}))
  const editor=await screen.findByRole('region',{name:'商品编辑'})
  await user.click(await within(editor).findByRole('button',{name:'发布修改'}))
  expect(editor).toBeVisible();expect(window.location.hash).toBe('#merchant')
  expect(screen.queryByRole('article',{name:'商品修改结果'})).not.toBeInTheDocument()
  await user.click(screen.getByRole('button',{name:'Agent'}))
  await user.click(screen.getByRole('button',{name:'新建会话'}))
  expect(new URLSearchParams(window.location.search).get('session')).toBeNull()
  await act(async()=>data.releasePublish())
  const reply=await screen.findByRole('article',{name:'商品修改结果'},{timeout:3500})
  expect(new URLSearchParams(window.location.search).get('session')).toBe(catalogSessionId)
  expect(await within(reply).findByText('提案确认完成，商品价格修改成功')).toBeVisible()
  await waitFor(()=>expect(reply).toHaveFocus())
  expect(data.writes.map(w=>w.path)).toEqual([`/commerce/products/${catalogProductId}/publish`])
})

async function openHistoricalDraft() {
  const {CommerceApp}=await import('./CommerceApp'),user=userEvent.setup()
  render(<CommerceApp />)
  await user.click(within(await screen.findByRole('region',{name:'商品价格调整方案'})).getByRole('button',{name:'查看详情'}))
  await user.click(await screen.findByRole('button',{name:'前往发布修改'}))
  const editor=await screen.findByRole('region',{name:'商品编辑'})
  await user.click(await within(editor).findByRole('button',{name:'发布修改'}))
  return {user,editor}
}

it('preserves the proposal origin when permission is rechecked before entering the editor',async()=>{
  const data=fixtures({restore:true,draft:true}),{CommerceApp}=await import('./CommerceApp'),user=userEvent.setup()
  render(<CommerceApp />)
  await user.click(within(await screen.findByRole('region',{name:'商品价格调整方案'})).getByRole('button',{name:'查看详情'}))
  await screen.findByRole('button',{name:'前往发布修改'})
  await act(async()=>window.dispatchEvent(new Event('focus')))
  await user.click(await screen.findByRole('button',{name:'前往发布修改'}))
  const editor=await screen.findByRole('region',{name:'商品编辑'})
  await user.click(await within(editor).findByRole('button',{name:'发布修改'}))
  const reply=await screen.findByRole('article',{name:'商品修改结果'},{timeout:3500})
  await waitFor(()=>expect(reply).toHaveFocus())
  expect(data.writes.map(w=>w.path)).toEqual([`/commerce/products/${catalogProductId}/publish`])
})

it('waits for the same identity to be verified if a successful publish arrives during a permission recheck',async()=>{
  const data=fixtures({restore:true,draft:true,holdPublish:true})
  await openHistoricalDraft()
  data.pauseAccess();await act(async()=>window.dispatchEvent(new Event('focus')))
  await screen.findByText('正在检查商品管理权限…')
  await act(async()=>data.releasePublish())
  expect(window.location.hash).toBe('#merchant')
  expect(screen.queryByRole('article',{name:'商品修改结果'})).not.toBeInTheDocument()
  await act(async()=>data.releaseAccess())
  const reply=await screen.findByRole('article',{name:'商品修改结果'},{timeout:3500})
  expect(window.location.hash).toBe('#agent')
  await waitFor(()=>expect(reply).toHaveFocus())
})

it('does not revive an old publication callback when access was revoked and subsequently granted again',async()=>{
  const data=fixtures({restore:true,draft:true,holdPublish:true})
  await openHistoricalDraft()
  data.revoke();await act(async()=>window.dispatchEvent(new Event('focus')))
  await screen.findByText('当前账号没有商品管理权限。')
  data.grant();await act(async()=>window.dispatchEvent(new Event('focus')))
  await screen.findByRole('heading',{name:'商品管理',level:1})
  await act(async()=>data.releasePublish())
  expect(window.location.hash).toBe('#merchant')
  expect(screen.queryByRole('article',{name:'商品修改结果'})).not.toBeInTheDocument()
})

it('expires the old publication source after confirmed access denial, even when a later recheck grants access',async()=>{
  const data=fixtures({restore:true,draft:true,holdPublish:true})
  await openHistoricalDraft()
  data.deny403();await act(async()=>window.dispatchEvent(new Event('focus')))
  await screen.findByText('无法确认商家权限，请重试。')
  data.grant();await act(async()=>window.dispatchEvent(new Event('focus')))
  await screen.findByRole('heading',{name:'商品管理',level:1})
  await act(async()=>data.releasePublish())
  expect(window.location.hash).toBe('#merchant')
  expect(screen.queryByRole('article',{name:'商品修改结果'})).not.toBeInTheDocument()
})

it('loads older owned turn pages to locate the original success reply after restoring the source session',async()=>{
  const data=fixtures({restore:true,draft:true,holdPublish:true,olderSource:true}),{CommerceApp}=await import('./CommerceApp'),user=userEvent.setup()
  render(<CommerceApp />)
  await user.click(await screen.findByRole('button',{name:'加载更多历史'}))
  const summary=await screen.findByRole('region',{name:'商品价格调整方案'})
  await user.click(within(summary).getByRole('button',{name:'查看详情'}))
  await user.click(await screen.findByRole('button',{name:'前往发布修改'}))
  const editor=await screen.findByRole('region',{name:'商品编辑'})
  await user.click(await within(editor).findByRole('button',{name:'发布修改'}))
  await user.click(screen.getByRole('button',{name:'Agent'}))
  await user.click(screen.getByRole('button',{name:'新建会话'}))
  await act(async()=>data.releasePublish())
  const reply=await screen.findByRole('article',{name:'商品修改结果'},{timeout:3500})
  expect(window.location.hash).toBe('#agent')
  expect(new URLSearchParams(window.location.search).get('session')).toBe(catalogSessionId)
  await waitFor(()=>expect(reply).toHaveFocus())
  expect(data.reads.filter(path=>path.includes('cursor=older-page'))).toHaveLength(2)
})

it('retains the original publication source through a successful permission recheck',async()=>{
  const data=fixtures({restore:true,draft:true,holdPublish:true})
  await openHistoricalDraft()
  await act(async()=>window.dispatchEvent(new Event('focus')))
  await waitFor(()=>expect(screen.queryByText('正在检查商品管理权限…')).not.toBeInTheDocument())
  await act(async()=>data.releasePublish())
  const reply=await screen.findByRole('article',{name:'商品修改结果'},{timeout:3500})
  expect(window.location.hash).toBe('#agent')
  await waitFor(()=>expect(reply).toHaveFocus())
})

it('does not navigate from a late successful receipt after merchant access is revoked',async()=>{
  const data=fixtures({restore:true,draft:true,holdPublish:true})
  await openHistoricalDraft()
  data.revoke()
  await act(async()=>window.dispatchEvent(new Event('focus')))
  await screen.findByText('当前账号没有商品管理权限。')
  await act(async()=>data.releasePublish())
  expect(window.location.hash).toBe('#merchant')
  expect(screen.queryByRole('article',{name:'商品修改结果'})).not.toBeInTheDocument()
})

it('does not return for a publication of a different draft revision',async()=>{
  fixtures({restore:true,draft:true,otherRevision:true})
  await openHistoricalDraft()
  await screen.findByText('商品修改成功，已发布到商城。')
  expect(window.location.hash).toBe('#merchant')
  expect(screen.queryByRole('article',{name:'商品修改结果'})).not.toBeInTheDocument()
})

it('closes an unrelated manual publication to its catalog row without returning to chat',async()=>{
  const data=fixtures({restore:true,draft:true}),{CommerceApp}=await import('./CommerceApp'),user=userEvent.setup()
  window.history.replaceState(null,'',`/demo/app?session=${catalogSessionId}#merchant`)
  render(<CommerceApp />)
  await user.click(await screen.findByRole('button',{name:`管理商品 · ${catalogDraft.name} · SKU: ${catalogDraft.sku}`}))
  const editor=await screen.findByRole('region',{name:'商品编辑'})
  await user.click(await within(editor).findByRole('button',{name:'发布修改'}))
  await screen.findByText('商品修改成功，已发布到商城。')
  await waitFor(()=>expect(screen.queryByRole('dialog',{name:'商品编辑'})).not.toBeInTheDocument(),{timeout:3000})
  expect(window.location.hash).toBe('#merchant')
  await waitFor(()=>expect(screen.getByRole('button',{name:`管理商品 · ${catalogDraft.name} · SKU: ${catalogDraft.sku}`})).toHaveFocus())
  expect(data.writes.map(w=>w.path)).toEqual([`/commerce/products/${catalogProductId}/publish`])
})

it('does not hand off a late catalog read after a new conversation is selected',async()=>{
  const data=fixtures({holdProposal:true}),user=await start()
  await waitFor(()=>expect(data.pendingReads()).toBeGreaterThan(0))
  await user.click(screen.getByRole('button',{name:'新建会话'}))
  await act(async()=>data.releaseProposal())
  expect(screen.queryByRole('dialog',{name:'正在执行商品提案'})).not.toBeInTheDocument()
  expect(window.location.hash).toBe('#agent')
  expect(data.writes.map(w=>w.path)).toEqual(['/agent/requests'])
})

it('returns a No decision to the source chat, focuses the saved-draft receipt and opens only its exact product publication page',async()=>{
  const data=fixtures({taskSnapshot:true}),user=await start()
  await user.click(within(await screen.findByRole('dialog',{name:'正在执行商品提案'})).getByRole('button',{name:'立即查看商品提案'}))
  const page=await screen.findByRole('main',{name:'商品提案页面'})
  await user.click(await within(page).findByRole('button',{name:'确认执行：保存草稿修改'}))
  await user.click(within(await screen.findByRole('dialog',{name:'商品提案执行成功'})).getByRole('button',{name:'否'}))
  const reply=await screen.findByRole('article',{name:'商品修改结果'})
  expect(reply).toHaveTextContent('提案确认完成，待前往发布页发布')
  expect(reply).not.toHaveTextContent('商品价格修改成功')
  expect(window.location.hash).toBe('#agent')
  await waitFor(()=>expect(reply).toHaveFocus())
  const task=screen.getByRole('region',{name:'任务核查结果'})
  expect(task).toHaveTextContent('提案确认完成')
  expect(task).not.toHaveTextContent(/是否需要确认|等待独立确认|请补充/)
  await user.click(within(reply).getByRole('button',{name:'前往商品发布页'}))
  expect(await screen.findByDisplayValue(catalogDraft.name)).toBeVisible()
  expect(data.writes.map(w=>w.path)).toEqual(['/agent/requests',`/commerce/proposals/${catalogProposalId}/confirm`])
})

it('recovers only the matching historical confirmation with a publication action and no replayed choice or model write',async()=>{
  const data=fixtures({restore:true,draft:true,taskSnapshot:true,unrelatedTurn:true}),{CommerceApp}=await import('./CommerceApp')
  render(<CommerceApp />)
  const reply=await screen.findByRole('article',{name:'商品修改结果'})
  expect(reply).toHaveTextContent('提案确认完成，待前往发布页发布')
  expect(within(reply).getByRole('button',{name:'前往商品发布页'})).toBeVisible()
  const matching=document.querySelector(`[data-run-id="${catalogRunId}"]`)!
  expect(within(matching as HTMLElement).getByRole('region',{name:'任务核查结果'})).not.toHaveTextContent(/是否需要确认|请补充|等待独立确认/)
  expect(matching).not.toHaveTextContent('提案已保存，请核对修改内容。')
  const other=document.querySelector('[data-run-id="19000000-0000-4000-8000-000000000002"]')!
  expect(other).toHaveTextContent('是否需要确认：是。提案等待确认。')
  expect(screen.queryByRole('dialog',{name:'商品提案执行成功'})).not.toBeInTheDocument()
  expect(data.writes).toHaveLength(0)
})

it('renders the audited published price change from the public snapshot instead of the working draft price',async()=>{
  const data=fixtures({restore:true,published:true,taskSnapshot:true,publicBeforePrice:10000,workingBeforePrice:17500}),{CommerceApp}=await import('./CommerceApp')
  render(<CommerceApp />)
  const reply=await screen.findByRole('article',{name:'商品修改结果'})
  expect(reply).toHaveTextContent('提案确认完成，商品价格修改成功')
  expect(reply).toHaveTextContent(/原商城售价.*CNY\s*100.00/)
  expect(reply).toHaveTextContent(/本次发布售价.*CNY\s*329.00/)
  expect(reply).toHaveTextContent(/差额.*\+CNY\s*229.00/)
  expect(reply).toHaveTextContent('上涨 229%')
  expect(reply).toHaveTextContent(catalogDraft.sku)
  expect(reply.querySelector('time')).toHaveAttribute('dateTime',catalogDate)
  expect(data.writes).toHaveLength(0)
})

it('waits for a delayed source verification after No before focusing the recovered confirmation receipt',async()=>{
  const data=fixtures({taskSnapshot:true}),user=await start()
  await user.click(within(await screen.findByRole('dialog',{name:'正在执行商品提案'})).getByRole('button',{name:'立即查看商品提案'}))
  const page=await screen.findByRole('main',{name:'商品提案页面'})
  await user.click(await within(page).findByRole('button',{name:'确认执行：保存草稿修改'}))
  const choice=await screen.findByRole('dialog',{name:'商品提案执行成功'})
  data.pauseProposalReads()
  await user.click(within(choice).getByRole('button',{name:'否'}))
  await waitFor(()=>expect(data.pendingReads()).toBeGreaterThan(0))
  await waitFor(()=>expect(screen.queryByRole('article',{name:'商品修改结果'})).not.toBeInTheDocument())
  await act(async()=>data.releaseProposal())
  const reply=await screen.findByRole('article',{name:'商品修改结果'})
  await waitFor(()=>expect(reply).toHaveFocus())
  expect(reply).toHaveTextContent('待前往发布页发布')
  expect(data.writes.filter(write=>write.path.endsWith('/confirm'))).toHaveLength(1)
})

it.each(['draft-history','published-history','no','publish'] as const)('keeps a real stale workflow and verified %s confirmation stable without repeated proposal/audit reads',async mode=>{
  const historical=mode==='draft-history'||mode==='published-history'
  const data=fixtures({restore:historical,draft:mode==='draft-history',published:mode==='published-history',taskSnapshot:true,realWorkflow:true})
  if(historical){const {CommerceApp}=await import('./CommerceApp');render(<CommerceApp />)}
  else {
    const user=await start()
    await user.click(within(await screen.findByRole('dialog',{name:'正在执行商品提案'})).getByRole('button',{name:'立即查看商品提案'}))
    const page=await screen.findByRole('main',{name:'商品提案页面'})
    await user.click(await within(page).findByRole('button',{name:'确认执行：保存草稿修改'}))
    const choice=await screen.findByRole('dialog',{name:'商品提案执行成功'})
    await user.click(within(choice).getByRole('button',{name:mode==='no'?'否':'是'}))
    if(mode==='publish'){
      const editor=await screen.findByRole('region',{name:'商品编辑'})
      await user.click(await within(editor).findByRole('button',{name:'发布修改'}))
      await waitFor(()=>expect(window.location.hash).toBe('#agent'),{timeout:3500})
    }
  }
  await waitFor(()=>expect(data.getReads[`/commerce/agent-runs/${catalogRunId}/proposals`]).toBeGreaterThan(0))
  await act(async()=>new Promise(resolve=>setTimeout(resolve,300)))
  for(const path of [`/commerce/agent-runs/${catalogRunId}/proposals`,`/commerce/proposals/${catalogProposalId}`,`/commerce/products/${catalogProductId}/audit`,`/agent/workflows/${data.workflowId}`]){
    expect(data.getReads[path]??0,`unexpected repeated reads: ${path}`).toBeLessThanOrEqual(6)
  }
  const matching=document.querySelector<HTMLElement>(`[data-run-id="${catalogRunId}"]`)!
  expect(within(matching).getByRole('region',{name:'任务核查结果'})).toHaveTextContent('提案确认完成')
  expect(matching).not.toHaveTextContent(/原任务等待确认|请回答是后继续|提案等待独立确认|是否需要确认|请补充|部分依据待核对|内容草稿/)
  const reply=screen.getByRole('article',{name:'商品修改结果'})
  expect(reply).toHaveTextContent(mode==='published-history'||mode==='publish'?'提案确认完成，商品价格修改成功':'提案确认完成，待前往发布页发布')
  const counts={...data.getReads}
  await act(async()=>new Promise(resolve=>setTimeout(resolve,150)))
  expect(data.getReads).toEqual(counts)
  expect(within(matching).getByRole('region',{name:'任务核查结果'})).toHaveTextContent('提案确认完成')
  expect(data.writes.filter(write=>write.path.endsWith('/confirm'))).toHaveLength(historical?0:1)
  expect(data.writes.filter(write=>write.path.endsWith('/publish'))).toHaveLength(mode==='publish'?1:0)
})

it('keeps a real-workflow publication stable through a genuine activity refresh and saved conversation reload',async()=>{
  const data=fixtures({restore:true,published:true,taskSnapshot:true,realWorkflow:true}),{CommerceApp}=await import('./CommerceApp'),user=userEvent.setup()
  render(<CommerceApp />)
  await screen.findByText('提案确认完成，商品价格修改成功')
  await user.click(screen.getByRole('button',{name:'我的任务'}))
  await screen.findByRole('region',{name:'我的任务列表'})
  await waitFor(()=>expect(screen.getByRole('region',{name:'任务核查结果'})).toHaveTextContent('提案确认完成'))
  await user.click(screen.getByRole('button',{name:'新建会话'}))
  await user.click(screen.getByRole('button',{name:`打开会话 ${catalogSessionId}`}))
  await screen.findByText('提案确认完成，商品价格修改成功')
  await act(async()=>new Promise(resolve=>setTimeout(resolve,300)))
  expect(screen.getByRole('region',{name:'任务核查结果'})).not.toHaveTextContent(/等待独立确认|请补充|部分依据待核对/)
  expect(screen.queryByRole('article',{name:'核对原商品提案并确认'})).not.toBeInTheDocument()
  expect(data.getReads[`/commerce/agent-runs/${catalogRunId}/proposals`]).toBeLessThanOrEqual(6)
  expect(data.getReads[`/commerce/products/${catalogProductId}/audit`]).toBeLessThanOrEqual(6)
  const counts={...data.getReads}
  await act(async()=>new Promise(resolve=>setTimeout(resolve,150)))
  expect(data.getReads).toEqual(counts)
  expect(data.writes).toHaveLength(0)
})

it('keeps a mixed pending real workflow honest when only its catalog proposal was applied',async()=>{
  const data=fixtures({restore:true,draft:true,taskSnapshot:true,realWorkflow:true,mixedWorkflow:true}),{CommerceApp}=await import('./CommerceApp')
  render(<CommerceApp />)
  await screen.findByText('提案确认完成，待前往发布页发布')
  await act(async()=>new Promise(resolve=>setTimeout(resolve,300)))
  const task=screen.getByRole('region',{name:'任务核查结果'})
  expect(task).toHaveTextContent('提案等待独立确认')
  expect(task).not.toHaveTextContent('提案确认完成')
  const workflow=screen.getByRole('article',{name:'核对原商品提案并确认'})
  expect(workflow).toHaveTextContent('另一项发货仍待确认')
  expect(workflow).toHaveTextContent('请回答是后继续')
  expect(data.getReads[`/commerce/agent-runs/${catalogRunId}/proposals`]).toBeLessThanOrEqual(3)
  expect(data.writes).toHaveLength(0)
})
