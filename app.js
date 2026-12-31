'use strict'
// Remove the local setup secret from navigation history before the first render.
let adminSetupKey=location.hash.match(/^#activate\/([A-Za-z0-9_-]{43})$/)?.[1]
if(adminSetupKey)history.replaceState(null,'','/#admin')
let refreshing=null
let networkEpoch=0
const $ = id => document.getElementById(id)
const page = $('page'), box = $('box')
const esc = s => String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const money = n => 'CA$'+n.toLocaleString('en-CA',{maximumFractionDigits:2})
const date = n => new Date(n*1000).toLocaleString('zh-CN',{hour12:false})
const clock = n => [Math.floor(n/60),n%60].map(x=>String(x).padStart(2,'0')).join(':')
const stage = {draft:'准备中',preview:'预览中',live:'竞价中',ended:'全场结束'}
const statusText = {refunding:'退款处理中',refund_failed:'退款失败 · 联系主办方',review:'待人工核对',sold:'已成交',unsold:'流拍',pending:'核对扣款中',paid:'已付款',failed:'待补款',late:'逾期',cancelled:'已取消 · 已退款',picked:'已取画',refunded:'已全额退款'}
let state, user, offset=0, busy=false, connected=false, stamp='', pending=null
let currentImage=0, timer, galleryFilter='all', pageKey='', beforeLogin=null
const now=()=>Date.now()/1000+offset
const remaining=l=>Math.max(0,Math.ceil(l.end-now()))
const lot=id=>state.lots.find(l=>l.id===Number(id))||state.orders.find(o=>o.lot===Number(id))?.artwork
const artwork=id=>state.library.find(l=>l.id===Number(id))
const route=()=>location.hash.slice(1)||'gallery'
const btn=(name,code,cls='')=>`<button class="${cls}" onclick="${code}">${name}</button>`
function toast(message){
 clearTimeout(timer)
 $('toast').textContent=message
 timer=setTimeout(()=>$('toast').textContent='',4800)
}
function orders(){
 return '<h1>我的订单</h1>'+orderList(false)
}
function orderList(host){
 return state.orders.filter(o=>host||o.email===user.email).map(o=>{
  const l=lot(o.lot)
  const canCancel=o.status==='paid'&&now()<o.closed+86400&&o.delivery?.state!=='shipped'
  return `<section class="entry">${pic(l)}<div>${info(l)}<small>${host?esc(o.email):'成交于 '+date(o.closed)}</small></div>
  <div>${money(o.amount/100)}<br><em>${statusText[o.status]}</em></div>
  <span>${o.fee?'费用 '+money(o.fee/100):''}${o.refund?' · 退款 '+money(o.refund/100):''}</span>
  <div>${btn('处理记录','timeline('+o.lot+')')}
  ${!host&&canCancel?btn('申请取消','cancelOrder('+o.lot+')','outline'):''}
  ${!host&&o.status==='failed'?'<p>请于 '+date(o.closed+86400)+' 前补款，暂停新出价。</p>'+btn('更换卡','payment()')+btn('补付全款','payOrder('+o.lot+')','cta'):''}
  ${deliveryTools(o,host)}
  ${host&&o.status==='paid'&&o.delivery?.state!=='shipped'?btn('异常退款','refundOrder('+o.lot+')'):''}</div></section>`
 }).join('')||'<p>暂无成交订单。</p>'
}
const order=id=>state.orders.find(o=>o.lot===id)
function timeline(id){
 modal(info(lot(id))+'原始成交价 '+money(order(id).amount/100)+' · '+date(order(id).closed)+order(id).events.map(e=>'<div class="row">'+date(e.stamp)+' '+statusText[e.status]+' '+money(e.cents/100)+'</div>').join(''))
}
function payOrder(id){
 modal(info(lot(id))+'当前测试方式：'+esc(state.method)+btn('补付 '+money(order(id).amount/100),'send(&quot;pay&quot;,{lot:'+id+'})','cta'))
}
function cancelOrder(id){
 const n=order(id).amount/100
 modal(`${pic(lot(id))}${info(lot(id))}<h2>确认取消？</h2>成交 ${money(n)} · 取消费 ${money(n/10)}<p>原路退还 ${money(n*.9)}</p>
 ${state.streak>=2?'<p class="warn">连续第三次取消后暂停新出价 7 天，已接受的出价仍有效。</p>':''}
 <button autofocus onclick="box.close()">保留订单</button>
 ${btn('确认取消并退回 '+money(n*.9),'send(&quot;cancel&quot;,{lot:'+id+',acknowledged:true,streak:'+(state.streak+1)+'})','cta')}`)
}
function deliveryTools(o,host){
 const d=o.delivery,id=o.lot
 if(o.status==='delivered')return '已签收 · '+date(d.changed)
 if(o.status!=='paid')return ''
 if(d?.state==='shipped')return '<p>已发货 · '+esc(d.carrier)+' '+esc(d.tracking)+'</p>'+(host?'':btn('确认收画','deliveryForm('+id+',&quot;receive&quot;)'))
 if(d?.state==='address')return btn(host?'核对地址并发货':'查看或修改地址','deliveryForm('+id+','+(host?'&quot;ship&quot;':'&quot;address&quot;')+')','cta')
 if(host)return btn(d?'调整取画安排':'安排取画','deliveryForm('+id+',&quot;ready&quot;)','outline')+(d?btn('核销取画码','deliveryForm('+id+',&quot;pickup&quot;)','cta'):'')
 return d?btn('查看取画码与地点','deliveryForm('+id+',&quot;code&quot;)','cta'):'<small>请等待主办方安排自提。</small>'+(state.shipping?btn('填写收货地址','deliveryForm('+id+',&quot;address&quot;)'):'')
}
statusText.delivered='已签收'
function deliveryForm(id,op){
 const o=order(id),d=o.delivery||{}
 const field=(key,label)=>`<label>${label}<input name="${key}" value="${esc(d[key])}" required></label>`
 const forms={
  ready:field('place','取画地点')+field('window','日期与时段（含时区）')+'<p>保存后买家在订单查看，旧取画码立即失效。</p>',
  code:'<p>'+esc(d.place)+' · '+esc(d.window)+'</p><h2>取画码 '+esc(d.code)+'</h2>当面交付时出示，请勿提前分享。',
  pickup:field('code','核对本人和画作，输入买家取画码')+'<p>交付后关闭取消入口。</p>',
  address:field('recipient','收件人')+field('phone','联系电话')+field('address','完整收件地址与邮编')+'请在寄出前与主办方确认安排。',
  ship:'<p>'+esc(d.recipient)+' · '+esc(d.phone)+'<br>'+esc(d.address)+'</p>成交满 24 小时后可登记已发出的包裹。'+field('carrier','承运方')+field('tracking','运单号'),
  receive:'请核对画作后再确认收货。'
 }
 const labels={ready:'保存取画安排',pickup:'核对并完成交付',address:'保存收件信息',ship:'登记已发货',receive:'确认已经收画'}
 modal(info(lot(id))+'<form id="delivery">'+forms[op]+(op==='code'?'':'<button class="cta">'+labels[op]+'</button>')+'</form>')
 $('delivery').onsubmit=async e=>{
  e.preventDefault()
  if(op==='code')return box.close()
  await send(op,{lot:id,version:d.version,...Object.fromEntries(new FormData(e.target))})
 }
}
function refundOrder(id){
 modal(info(lot(id))+'全额退款，不计主动取消<select id="reason"><option>无法交付</option><option>描述不符</option></select>'+btn('确认全额退回 '+money(order(id).amount/100),'send(&quot;refund&quot;,{lot:'+id+',reason:$(\'reason\').value})','cta'))
}
function hostBar(){
 return '<div class="tools"><a href="#library">作品库</a><a href="#setup">场次设置</a><a href="#host">现场控制</a><a href="#ledger">订单核对</a><a href="#screen" target="_blank">打开大屏 ↗</a></div>'
}
function paymentNotice(){
 if(state.test)return '测试结算，不会真实扣款。'
 if(state.sandbox)return 'Stripe 测试环境，不会真实扣款。'
 return '未配置付款验证，买家无法出价，倒计时结束后作品将流拍。'
}
function auctionReady(){
 return state.test||state.sandbox
}
function launchButton(){
 if(!auctionReady())return '<p class="notice">付款验证未配置，正式开拍已暂停。可以先保存草稿或开放预览。</p><button class="cta" disabled>保存并开拍</button>'
 return btn('保存并开拍','startSale()','cta')
}
function saleAction(l){
 if(l.archived)return ''
 const current=lot(l.id)
 if(current)return relistButton(current)||'<small>'+esc(statusText[current.status]||'已在本场')+'</small>'
 if(state.stage==='live'&&!auctionReady())return '<small>付款未配置 · 暂停追加</small>'
 if(state.stage==='live')return btn('追加到本场并开拍','appendArtwork('+l.id+')','outline')
 if(state.stage==='ended')return btn('加入新场次','relist('+l.id+')','outline')
 return '<button class="outline" data-add-lot onclick="selectArtwork('+l.id+')">加入本场</button>'
}
async function appendArtwork(id){
 const l=artwork(id)
 const version=state.version
 if(!confirm(paymentNotice()+'\n确认立即开拍《'+l.name+'》？起拍价 '+money(l.price)+'，最低加价 '+money(l.step)+'。独立计时 '+state.duration+' 分钟，其他作品的截止时间保持不变。'))return
 await send('append',{id,version})
 location.hash='host'
 toast('已加入本场，开始独立计时')
}
function library(){
 return '<h1>拍卖品管理</h1><p>保存后仅管理员可见。加入本场后，在场次设置中开放预览。</p>'+btn('＋ 添加拍卖品','editArt()','outline')+state.library.map(l=>`<div class="entry">
 <img src="${esc(l.images[0])}" alt=""><div>${info(l)}${l.archived?'已归档':''}</div><b>${money(l.price)}</b>
 ${btn('编辑','editArt('+l.id+')')}${saleAction(l)}
 ${btn(l.archived?'恢复':'归档','archive('+l.id+')')}</div>`).join('')
}
function selectArtwork(id){
 arrangement=saleDraft()
 const {price,step}=artwork(id)
 arrangement.items.push({id,price,step})
 location.hash='setup'
 toast('已选入，请保存本场草稿或开放预览')
}
function archive(id){return send('archive',{id,archived:!artwork(id).archived})}
function editArt(id){
 const version=state.version
 const l=artwork(id)||{step:50,images:[]}
 const field=(key,label,type='text',required=false)=>`<label>${label}<input name="${key}" type="${type}" ${required?'required':''} ${type==='number'?'min="1" max="999999999"':''} value="${esc(l[key])}"></label>`
 modal(`<form id="edit"><h2>${id?'编辑拍卖品':'添加拍卖品'}</h2>
 <small>图片按顺序排列，首张为封面。重新上传会替换原图。</small>
 <div class="tools">${l.images.map(s=>'<img class="thumb" src="'+esc(s)+'">').join('')}</div>
 <label>1–6 张 · JPG / PNG / WebP · 每张 ≤ 10 MB<input type="file" id="images" multiple accept="image/png,image/jpeg,image/webp"></label>
 ${field('name','作品名','text',true)}
 <label>复用画家资料<select id="reuse"><option value="">新建画家</option>${state.library.map(a=>'<option value="'+a.id+'">'+esc(a.artist)+' / '+esc(a.profile)+' · '+esc(a.name)+'</option>').join('')}</select></label>
 ${field('artist','画家姓名','text',true)}${field('profile','画家档案标记（同名时区分）')}${field('bio','画家介绍')}${field('link','画家介绍链接','url')}
 ${field('width','宽（厘米）','number',true)}${field('height','高（厘米）','number',true)}
 ${field('year','创作年份')}${field('material','材质')}${field('description','作品介绍')}
 <fieldset><legend>看画与交付</legend>
 <small>建议依次上传正面、签名、背面、画框、瑕疵和上墙图。请勿公开私人取画地址。</small>
 ${field('frame','画框与装裱')}${field('signature','签名位置与背面标记')}${field('condition','品相及瑕疵')}
 ${field('video','笔触视频链接（HTTPS）','url')}${field('pickup','自提城市、可取画时间与配送费用说明')}
 </fieldset>
 ${field('price','起拍价 CAD','number',true)}${field('step','最低加价 CAD','number',true)}
 <button class="cta">保存作品</button></form>`)
 const form=$('edit')
 $('reuse').onchange=e=>{
  const artist=artwork(e.target.value)||{}
  for(const name of ['artist','profile','bio','link'])form.elements.namedItem(name).value=artist[name]||''
 }
 form.onsubmit=async e=>{
  e.preventDefault()
  const fields=Object.fromEntries(new FormData(form))
  for(const key of ['width','height','price','step'])fields[key]=Number(fields[key])
  const files=[...$('images').files]
  if(files.length>6||files.some(f=>f.size>10485760))throw Error('最多 6 张，每张至多 10 MB')
  if(!files.length&&!l.images.length)throw Error('请添加至少一张作品图片')
  const submit=form.querySelector('.cta')
  submit.disabled=true
  try{
   const images=files.length?await Promise.all(files.map(readPhoto)):l.images
   if(!form.isConnected||!box.open)return toast('编辑已关闭，未提交')
   await send('save',{...fields,id,images,version})
   if(!id&&route()!=='gallery')location.hash='library'
   const action={live:'追加到本场并开拍',ended:'加入新场次'}
   toast(id?'拍卖品已更新':'已保存到作品库，点击「'+(action[state.stage]||'加入本场')+'」安排拍卖')
  }finally{submit.disabled=false}
 }
}
function readPhoto(file){
 return new Promise((resolve,reject)=>{
  const reader=new FileReader()
  reader.onerror=()=>reject(Error('图片读取失败'))
  reader.onload=async()=>{
   const image=new Image()
   image.src=reader.result
   try{await image.decode();resolve(reader.result)}
   catch(e){reject(Error('无法解码图片 '+file.name))}
  }
  reader.readAsDataURL(file)
 })
}
let arrangement=null
function saleDraft(){
 return {version:state.version,items:state.lots.map(l=>({id:l.id,price:l.price,step:l.step})),duration:state.duration,title:state.title}
}
function relistButton(l){
 return state.stage==='ended'&&l.status==='unsold'?btn('重新上架','relist('+l.id+')','outline'):''
}
function batchRelist(){
 const choices=state.lots.filter(l=>l.status==='unsold'&&artwork(l.id)&&!artwork(l.id).archived)
 if(!choices.length)return ''
 return '<section class="notice"><h2>选择作品再拍</h2><p>按上次的起拍价和最低加价建立新场次，可在下一步调整。</p>'+
 choices.map(l=>'<label><input type="checkbox" data-relist value="'+l.id+'" checked> '+esc(l.name)+' · '+money(l.price)+'</label>').join('')+
 btn('安排所选作品','relistSelected()','outline')+'</section>'
}
function relistSelected(){
 const ids=[...page.querySelectorAll('[data-relist]:checked')].map(el=>Number(el.value))
 if(!ids.length)return toast('请先勾选要再拍的作品')
 relist(ids[0],ids)
}
function relist(id,ids=[id]){
 const l=lot(id)||artwork(id)
 arrangement={...saleDraft(),items:ids.map(key=>{const a=lot(key)||artwork(key);return {id:key,price:a.price,step:a.step}}),relist:true,title:ids.length>1?'油画专场 · 再拍':('新场次 · '+l.name).slice(0,120)}
 if(route()==='setup')return render(true)
 location.hash='setup'
}
function setup(){
 if(state.stage==='ended'&&!arrangement?.relist)return '<h2>本场已结束</h2><p>选择新作品或流拍作品，安排下一场。</p>'+batchRelist()+library()
 if(state.stage==='live')return '<h2>本场竞价中</h2><p>可追加作品，已有作品的竞价条件已锁定。</p>'+library()
 if(!arrangement)arrangement=saleDraft()
 const d=arrangement
 if(d.version!==state.version)return '<p>其他设备已修改场次。请重载后核对作品和价格。</p>'+btn('重新载入场次','arrangement=null;render(true)','outline')
 return `<h1 id="setupLots">场次设置</h1><label>日期 · 主题 · 序号<input id="title" value="${esc(d.title)}" oninput="arrangement.title=this.value"></label>
 <label>时长<select onchange="arrangement.duration=+this.value">${[3,5,10].map(n=>'<option value="'+n+'" '+(n===d.duration?'selected':'')+'>'+n+' 分钟</option>').join('')}</select></label>
 ${d.relist?'<p>保存后将建立新场次，原场次的成交订单保留。</p>':''}
 <div class="tools">${state.library.filter(l=>!l.archived&&(!lot(l.id)||lot(l.id).status==='unsold')&&!d.items.some(a=>a.id===l.id)).map(l=>btn('＋ '+esc(l.name),'addLot('+l.id+')')).join('')}</div>
 ${d.items.map((l,i)=>`<div class="entry"><img src="${esc(artwork(l.id).images[0])}" alt=""><span>${esc(artwork(l.id).name)}</span>
 <label>场内起拍价<input type="number" min="1" value="${l.price}" oninput="arrangement.items[${i}].price=this.valueAsNumber"></label>
 <label>最低加价<input type="number" min="1" value="${l.step}" oninput="arrangement.items[${i}].step=this.valueAsNumber"></label>
 <div>${i?btn('↑','move('+i+',-1)'):''}${i<d.items.length-1?btn('↓','move('+i+',1)'):''}${btn('移除','move('+i+',0)')}</div></div>`).join('')}
 <div class="tools">${btn('保存草稿','prepare(false)')}${btn('开放预览','prepare(true)')}${state.stage==='preview'?btn('撤回预览','send(&quot;withdraw&quot;,{version:state.version})'):''}</div>
 <p>开拍使用已保存的场次。所有在场作品将同时开始计时，价格与顺序随即锁定。</p>
 ${launchButton()}`
}
function addLot(id){const {price,step}=artwork(id);arrangement.items.push({id,price,step});render(true)}
function move(i,d){
 const items=arrangement.items,item=items.splice(i,1)[0]
 if(d)items.splice(i+d,0,item)
 render(true)
}
async function prepare(open){
 await send('prepare',{...arrangement,public:open})
 arrangement=null
 render(true)
}
async function startSale(){
 if(!auctionReady())return toast(paymentNotice())
 if(!arrangement.items.length)return toast('请先选择至少一幅作品')
 if(!confirm(paymentNotice()+'\n确认开拍 '+arrangement.items.length+' 幅作品？'))return
 await send('prepare',{...arrangement,public:true,start:true})
 arrangement=null
 location.hash='host'
}
function hostPage(){
 const unfinished=state.lots.filter(l=>l.status==='live')
 return `<h1>${esc(state.title)} · ${stage[state.stage]}</h1>
 <p>竞价中 ${unfinished.length}　成交 ${state.lots.filter(l=>l.status==='sold').length}　流拍 ${state.lots.filter(l=>l.status==='unsold').length}</p>
 <div class="tools">${btn('总览','project(0)')}${btn(state.screen.paused?'继续轮播':'暂停轮播','pauseScreen()')}${btn('上一页','turn(-1)')}${btn('下一页','turn(1)')}</div>
 ${state.stage==='ended'?batchRelist():''}
 ${state.lots.map(l=>listRow(l,true)+relistButton(l)+(state.screen.item===l.id?'<em>投屏中</em><div class="tools">'+l.images.map((s,i)=>btn('图 '+(i+1),'project('+l.id+','+(i+1)+')')).join('')+'</div>':'')).join('')}
 ${unfinished.length?btn('提前结束全场','stopDialog()','danger'):''}`
}
function stopDialog(){
 modal('<h2>提前结束全部竞价？</h2>'+state.lots.filter(l=>l.status==='live').map(l=>'<p>'+esc(l.name)+' · '+esc(l.bids[0]?.name||'无人出价')+' · '+money(l.current)+'</p>').join('')+btn('继续拍卖','box.close()','outline')+btn('确认立即截拍','stopSale('+state.version+')','cta'))
 box.querySelector('.outline').focus()
}
async function stopSale(version){
 try{await send('stop',{version})}
 catch(error){if(error.message.includes('重新确认')){await sync();stopDialog()}throw error}
}
function displayPage(){
 const s=state.screen,total=Math.max(1,Math.ceil(state.lots.length/6))
 const turns=s.paused||s.item?0:Math.max(0,Math.floor((now()-(s.since||state.changed))/10))
 return ((s.page||1)-1+turns)%total
}
function project(item,image=1,page=1,paused=!!state.screen.paused){return send('display',{item,image,page,paused})}
function pauseScreen(){return project(state.screen.item||0,state.screen.image||1,displayPage()+1,!state.screen.paused)}
function turn(d){
 const n=Math.max(1,Math.ceil(state.lots.length/6))
 return project(0,1,(displayPage()+n+d)%n+1,true)
}
function qr(l){
 const link=location.origin+'/#lot/'+l.id
 return '<a href="'+link+'"><img class="qr" src="/qr/'+l.id+'" alt="扫码看画"></a>'
}
function wall(){
 const s=state.screen,l=lot(s.item),p=displayPage(),items=state.lots.slice(p*6,p*6+6)
 const cols=items.length<=3?items.length:items.length===4?2:3
 return `<div class="row"><h1>${esc(state.title)}</h1><span>${stage[state.stage]}　${p+1} / ${Math.max(1,Math.ceil(state.lots.length/6))}</span>
 ${btn('全屏','document.documentElement.requestFullscreen()')}${btn('退出','location.hash=&quot;gallery&quot;')}</div>
 ${l?detail(l,true):'<div class="grid" style="--cols:'+cols+';--height:'+(items.length<=3?'53vh':'23vh')+'">'+items.map(x=>tile(x,true)).join('')+'</div>'}`
}
function feature(id){if(state.host)project(id);else location.hash='lot/'+id}
const notified=new Set()
const extended=new Map()
let watched=new Set()
function tick(){
 if(!state)return
 const urgent=state.lots.filter(l=>(route()==='host'||l.mine.length||watched.has(l.id))&&l.status==='live'&&remaining(l)<=30&&remaining(l)>0)
 if(!box.open&&urgent.length&&route()!=='screen'){
  const l=urgent.find(x=>!notified.has(x.id+':'+x.end))
  if(l){notified.add(l.id+':'+l.end);$('toast').innerHTML=esc(l.name)+(l.leading?' 你正在领先 · 即将截拍 ':l.mine.length?' 已被超价 · 即将截拍 ':' 即将截拍 ')+money(l.current)+' <a href="#lot/'+l.id+'">去看看 ↗</a>';clearTimeout(timer);timer=setTimeout(()=>$('toast').textContent='',6000)}
 }
 document.querySelectorAll('[data-time]').forEach(el=>{
  const l=lot(el.dataset.time)
  if(!l){el.textContent='已移除';return}
  const s=remaining(l)
  el.textContent=!connected?'断线':statusText[l.status]||(l.status==='preview'?'等待开拍':s?clock(s):'核对结果')
  el.classList.toggle('hot',l.status==='live'&&s<=10)
 })
 document.querySelectorAll('[data-bid]').forEach(el=>{
  const l=lot(el.dataset.bid)
  el.disabled=!connected||!l||l.status!=='live'||!remaining(l)||l.leading
  el.textContent=!connected?'等待重连':!l?'已移除':statusText[l.status]||(l.status==='preview'?'等待开拍':!remaining(l)?'核对结果':l.leading?'你正在领先':'出价')
 })
 if($('confirmBid')){
  if(lot($('confirmBid').dataset.id))quote()
  else box.close()
 }
}
function render(force=false){
 watched=new Set(savedLots())
 const [view,id]=route().split('/')
 const next=[route(),state.version,state.stage,state.method,state.until,state.streak,user?.email,state.host,state.sandbox,state.mailReady,
  JSON.stringify(state.orders),JSON.stringify(state.subscriptions),JSON.stringify(state.screen),view==='screen'?displayPage():0,state.test].join('|')
 if(next===stamp&&!force)return tick()
 stamp=next
 document.body.className=view==='screen'?'wall':view==='lot'?'C':view==='list'||view==='host'?'B':''
 $('nav').innerHTML='<a href="#">本场作品</a><a href="#list">竞价表</a>'+(state.host?'<a href="#library">拍卖品管理</a><a href="#host">主办方</a>':'<a href="#mine">我的竞价</a><a href="#orders">订单</a>'+(user?'':'<a href="#admin">管理员</a>'))
 $('user').innerHTML=user?btn('你好，'+esc(user.name)+' · 我的账户 ▾','account()'):btn('你好，请登录','enter(null)')+'│'+btn('免费注册','beforeLogin=null;auth(true)')
 const hostPages={host:hostPage,library,setup,ledger:()=>orderList(true)}
 const privatePages={orders,mine:myBids}
 const oldPrices=new Map([...page.querySelectorAll('[data-price]')].map(el=>[el.dataset.price,el.textContent]))
 const expanded=[...page.querySelectorAll('details')].map(el=>el.open)
 const same=pageKey===route()
 pageKey=route()
 if(view==='admin')page.innerHTML=state.host?hostBar()+library():user?'<h2>当前为买家账户</h2>'+btn('切换到管理员','enter(null)','outline'):'<h1>管理员登录</h1><p>登录后可上传作品、设置起拍价并安排拍卖。</p>'+btn('登录管理后台','enter(null)','cta')
 else if(Object.hasOwn(hostPages,view))page.innerHTML=state.host?hostBar()+hostPages[view]():'<h2>仅限主办方</h2>'
 else if(Object.hasOwn(privatePages,view))page.innerHTML=user?privatePages[view]():btn('登录后查看','enter(null)','cta')
 else if(view==='screen')page.innerHTML=wall()
 else if(view==='lot')page.innerHTML='<a href="#">← 本场全部作品</a>'+detail(lot(id))
 else if(view==='list')page.innerHTML='<h1>竞价表</h1>'+state.lots.map(l=>listRow(l)).join('')
 else page.innerHTML=gallery()+pendingArtworks()
 if(state.host&&view==='gallery'&&state.stage==='ended')page.insertAdjacentHTML('afterbegin',batchRelist())
 if(state.host&&view!=='screen'&&view!=='library'&&view!=='admin'){
  page.insertAdjacentHTML('afterbegin','<div class="tools"><button class="cta" data-upload onclick="editArt()">＋ 上传作品</button><a href="#library">管理作品</a><a href="#setup">场次设置</a></div>')
 }
 if(view!=='screen'&&!state.test&&!state.sandbox)page.insertAdjacentHTML('afterbegin','<small>付款验证未配置 · 暂停新出价</small>')
 if(view!=='screen'&&state.test)page.insertAdjacentHTML('afterbegin','<small>测试结算 · 不会真实扣款</small>')
 if(view!=='screen'&&state.sandbox)page.insertAdjacentHTML('afterbegin','<small>Stripe 测试环境 · 不会真实扣款</small>')
 
 if(same)page.querySelectorAll('details').forEach((el,i)=>{if(i<expanded.length)el.open=expanded[i]})
 page.querySelectorAll('[data-price]').forEach(el=>{if(oldPrices.has(el.dataset.price)&&oldPrices.get(el.dataset.price)!==el.textContent)el.classList.add('flash')})
 tick()
}
let touch
page.ontouchstart=e=>{touch=e.target.closest('.split section>img')&&e.touches.length===1?e.touches[0].clientX:null}
page.ontouchend=e=>{
 if(touch==null||!route().startsWith('lot/'))return
 const delta=e.changedTouches[0].clientX-touch
 const l=lot(route().split('/')[1])
 if(l&&Math.abs(delta)>55)photoIndex((currentImage+(delta<0?1:-1)+l.images.length)%l.images.length)
}
window.onhashchange=()=>{
 beforeLogin=null
 box.close()
 currentImage=0
 if(route()!=='setup')arrangement=null
 if(state)render(true)
 scrollTo(0,0)
}
window.addEventListener('offline',()=>{
 networkEpoch++
 connected=false
 $('offline').hidden=false
 $('offline').textContent='离线中 · 暂停出价，等待重新连接'
 tick()
})
window.addEventListener('online',sync)
setInterval(tick,250)
// Keep the final seconds responsive without polling idle exhibitions at live speed.
function scheduleSync(){
 const live=state?.stage==='live'
 const closing=live&&state.lots.some(l=>l.status==='live'&&remaining(l)<=10)
 const delay=!connected?1200:!live?1200:closing?200:400
 setTimeout(()=>sync().finally(scheduleSync),delay)
}
sync().finally(scheduleSync)
sync().then(async()=>{
 if(adminSetupKey){setupAdmin();return}
 const sid=new URLSearchParams(location.search).get('setup')
 if(!sid)return
 history.replaceState(null,'','/')
 if(!user)return toast('请登录后再次验证付款方式')
 await request('api',{op:'verify',session:sid})
 await sync()
 const target=sessionStorage.getItem('bindTarget')
 sessionStorage.removeItem('bindTarget')
 if(target&&lot(target))location.hash='lot/'+Number(target)
 toast('已验证付款方式，请核对最新价格')
})
function modal(html){
 box.innerHTML='<div class="row"><small>RIVE　/　岸上画廊</small>'+btn('关闭 ×','box.close()')+'</div>'+html+'<p id="problem" role="alert"></p>'
 if(!box.open)box.showModal()
 box.scrollTop=0
}
function report(err){
 if(box.open)$('problem').textContent=err.message
 else toast(err.message)
}
window.addEventListener('unhandledrejection',e=>report(e.reason))
class UnverifiedResponse extends Error {}
async function request(path,data){
 const response=await fetch('/'+path,{cache:'no-store',signal:AbortSignal.timeout(12000),
  ...(data?{method:'POST',headers:{'Content-Type':'application/json','X-Account':encodeURIComponent(user?.email||'')},body:JSON.stringify(data)}:
    {headers:{'X-Revision':state?.revision||'','X-Bid-Request':pending?.request||''}})})
 if(!response.headers.get('Content-Type')?.includes('application/json'))throw new UnverifiedResponse('服务不可用，请检查连接')
 if(response.status>=500)throw new UnverifiedResponse('服务未确认请求结果，请核对记录')
 const result=await response.json()
 if(!response.ok)throw Error(result.error||'请求失败')
 return result
}
function applyState(next){
 const old=state
 state=next
 if(next.stage!=='live')extended.clear()
 offset=state.now-Date.now()/1000
 connected=true
 $('offline').hidden=true
 if(old&&route().startsWith('lot/')&&!lot(route().split('/')[1]))toast('本作品已移出，返回全场')
 if(old&&old.stage==='preview'&&old.version!==next.version&&next.stage==='preview')toast('本场作品信息已更新')
 if(old&&old.stage==='ended'&&['preview','live'].includes(next.stage)){
  const back=next.lots.filter(l=>watched.has(l.id)&&old.lots.some(a=>a.id===l.id&&a.status==='unsold'))
  if(back.length)toast('收藏作品重新上架：'+back.map(l=>l.name).join('、'))
 }
 if(old&&old.stage==='live'){
  for(const l of state.lots){
   const prev=old.lots.find(x=>x.id===l.id)
   if(prev&&prev.count!==l.count){
    if(l.end>prev.end)extended.set(l.id,l.end)
    if(prev.leading&&!l.leading)toast(l.name+' 已被超价 · '+money(l.current)+(l.end>prev.end?' · 已重新计时 3 分钟':''))
    else if(l.end>prev.end&&(state.host||l.mine.length||watched.has(l.id)||route()==='lot/'+l.id))toast(l.name+' 收到新出价，重新计时 3 分钟 · '+date(l.end))
   }
  }
 }
 render()
}
function clearIdentity(){
 box.close()
 box.replaceChildren()
 pending=null
 user=null
 galleryFilter='all'
 state=null
 page.replaceChildren()
 $('user').replaceChildren()
 $('nav').replaceChildren()
 $('toast').textContent=''
 stamp=''
 arrangement=null
 beforeLogin=null
 sessionStorage.removeItem('checkBid')
}
function sync(){
 if(refreshing)return refreshing
 refreshing=poll().finally(()=>{refreshing=null})
 return refreshing
}
async function poll(){
 if(busy)return
 busy=true
 try{
  if(!pending&&sessionStorage.getItem('checkBid')){
   const saved=JSON.parse(sessionStorage.getItem('checkBid'))
   if(!user||user.email===saved.email)pending=saved
  }
  const epoch=networkEpoch
  const next=await request('state')
  if(epoch!==networkEpoch||!navigator.onLine)throw Error('连接变化，正在重新同步')
  const me=next.user
  if(state&&(user?.email!==me?.email||user?.host!==me?.host))clearIdentity()
  user=me
  if(next.unchanged){
   state.now=next.now
   offset=next.now-Date.now()/1000
   connected=true
   $('offline').hidden=true
   render()
   return
  }
  if(pending){
   const found=next.receipt?.lot===pending.lot&&next.receipt.amount===pending.amount
   sessionStorage.removeItem('checkBid')
   pending=null
   if(found){box.close();toast('已核实，出价成功')}
   else toast('暂未查到出价，请核对最新价格与个人记录')
  }
  applyState(next)
 }catch(error){
  connected=false
  $('offline').hidden=false
  $('offline').textContent='连接中断 · '+error.message+' · 正在重连，请先核实出价'
  tick()
 }finally{busy=false}
}
async function send(op,data={}){
 if(refreshing)await refreshing
 if(op==='bid'&&!connected)throw Error('连接中断，请重新核对')
 if(busy)throw Error('正在同步，请再试一次')
 busy=true
 try{
  const result=await request('api',{op,...data})
  box.close()
  applyState(result)
  return result
 }catch(error){
  if(error instanceof TypeError||error instanceof SyntaxError||error instanceof UnverifiedResponse||error.name==='TimeoutError'){
   connected=false
   $('offline').hidden=false
  }
  throw error
 }finally{busy=false}
}
function setupAdmin(){
 modal(`<form id="adminSetup"><h2>设置管理员密码</h2>
 <p>登录名 <b>admin</b> · 该账户可以管理作品和场次。</p>
 <label>新密码<input id="adminPassword" type="password" minlength="12" maxlength="128" required autocomplete="new-password" placeholder="至少 12 位"></label>
 <label>再次输入密码<input id="adminRepeat" type="password" required autocomplete="new-password"></label>
 <button class="cta">设置密码并进入拍卖品管理</button></form>`)
 $('adminSetup').onsubmit=async e=>{
  e.preventDefault()
  const password=$('adminPassword').value
  if(password!==$('adminRepeat').value)throw Error('两次密码不一致，请重新输入')
  const button=e.target.querySelector('.cta')
  button.disabled=true
  try{
   if(refreshing)await refreshing
   user=await request('activate-admin',{secret:adminSetupKey,password})
   adminSetupKey=null
   box.close()
   location.hash='library'
   await sync()
  }finally{button.disabled=false}
 }
}
function auth(register=false){
 const adminLogin=!register&&route()==='admin'
 modal(`<form id="auth"><h2>${register?'注册藏家账户':adminLogin?'管理员登录':'欢迎回来'}</h2>
 ${register?'<label>公开昵称<input name="name" required maxlength="24" autocomplete="nickname"></label>':''}
 <label>${register?'电子邮箱':adminLogin?'管理员账号':'邮箱或管理员账号'}<input type="${register?'email':'text'}" name="email" autocomplete="username" required ${adminLogin?'value="admin" readonly':''}></label>
 <label>密码<input type="password" name="password" placeholder="至少 8 位" minlength="8" maxlength="128" required autocomplete="${register?'new':'current'}-password"></label>
 <button type="button" onclick="togglePassword(this)">显示密码</button>
 <button class="cta">${register?'注册并登录':'登录'}</button>
 ${adminLogin?'':`<button type="button" onclick="auth(${!register})">${register?'已有账户？登录':'新藏家？免费注册'}</button>`}</form>`)
 $('auth').onsubmit=async e=>{
  e.preventDefault()
  const data=Object.fromEntries(new FormData(e.target))
  const button=e.target.querySelector('.cta')
  button.disabled=true
  try{
   if(refreshing)await refreshing
   user=await request(register?'register':'login',data)
   box.close()
   stamp=''
   await sync()
   const callback=beforeLogin
   beforeLogin=null
   if(user?.host)location.hash='library'
   else if(callback&&user)callback()
  }finally{button.disabled=false}
 }
 $('auth').querySelector('input:not([readonly])').focus()
}
function togglePassword(b){
 const input=$('auth').elements.namedItem('password')
 input.type=input.type==='password'?'text':'password'
 b.textContent=input.type==='text'?'显示密码':'隐藏密码'
}
function enter(callback){beforeLogin=callback;auth()}
function manageAlerts(){
 modal('<h2>我的邮件提醒</h2><p>仅接收已订阅作品的超价、临近截拍和再拍提醒。</p>'+
 (state.subscriptions||[]).map(id=>'<div class="row">'+esc(lot(id)?.name||'作品 #'+id)+btn('取消订阅','subscribe('+id+',false)')+'</div>').join(''))
}
function account(){
 modal(`<h2>${esc(user.name)}</h2>${esc(user.email)}
 <p>${state.until?'暂停出价至 '+date(state.until):'连续取消 '+state.streak+' 幅'}</p>
 ${btn('我的竞价','box.close();location.hash="mine"')}${btn('我的订单','box.close();location.hash="orders"')}
 ${(state.subscriptions||[]).length?btn('我的邮件提醒','manageAlerts()'):''}${btn('付款方式','payment()')}<hr>${btn('退出登录','signOut()')}`)
}
async function signOut(){
 if(refreshing)await refreshing
 await request('logout',{})
 clearIdentity()
 location.hash=''
 await sync()
}
function payment(id=0){
 if(state.sandbox){
  modal('<h2>验证付款方式</h2><p>Stripe 测试环境。换卡适用于所有尚未截拍的作品。</p><label><input id="agree" type="checkbox"> 授权中标时逐幅自动扣全款，成交后未满 24 小时且自提前主动取消收取 10%，连续三次暂停新竞价 7 天。</label>'+btn('前往 Stripe 验证','checkout('+id+')','cta'))
  return
 }
 if(!state.test)return modal('<h2>付款方式</h2>支付服务尚未接通，暂时无法授权或出价。')
 modal(`<h2>绑定测试付款方式</h2><p>本地测试环境 · 不收取真实资金</p>
 <p>换卡适用于所有尚未截拍的作品。</p>
 <select id="method"><option value="ok">测试卡 · 付款成功</option><option value="fail">测试卡 · 扣款失败</option><option value="invalid">验证失败</option></select>
 <label><input id="agree" type="checkbox"> 授权逐幅中标自动全额扣款，确认成交后 24 小时内且取画前主动取消须付 10%，连续 3 次暂停新出价 7 天。</label>
 ${btn('确认绑定','bindMethod('+id+')','cta')}`)
}
async function checkout(id){
 if(!$('agree').checked)throw Error('请先勾选授权')
 const result=await request('api',{op:'checkout',consent:true})
 sessionStorage.setItem('bindTarget',String(id))
 location.assign(result.url)
}
async function bindMethod(id){
 if(!$('agree').checked)throw Error('请阅读并勾选授权')
 if($('method').value==='invalid')throw Error('验证失败，请重新选择')
 await send('bind',{consent:true,method:$('method').value})
 if(id)bid(id)
}
function info(l){return `<small>LOT ${String(l.id).padStart(3,'0')}　/　${esc(l.artist)}</small><h2>${esc(l.name)}</h2>`}
function pic(l,j=0,interactive=true){return `<img alt="${esc(l.name)}" src="${esc(l.images[j]||l.images[0])}" ${interactive?'onclick="zoom('+l.id+','+j+')"':''}>`}
function amount(l){
 const amountLabel=l.status==='sold'?'成交价':l.bids.length?'当前最高价':'起拍价'
 const leader=l.bids.length?esc(l.bids[0].name)+(l.status==='sold'?' 中标':' 领先'):'暂无出价'
 return `<div class="row"><span><small>${amountLabel}</small><br><b data-price="${l.id}">${money(l.current)}</b></span>
 <time data-time="${l.id}"></time></div><small>${leader}　·　最低加价 ${money(l.step)}</small>`
}
function savedKey(){
 return 'rive.favorites.'+(user?.email||'guest')
}
function savedLots(){
 let ids
 try{ids=JSON.parse(localStorage.getItem(savedKey())||'[]')}
 catch(error){
  if(!(error instanceof SyntaxError||error.name==='SecurityError'))throw error
  console.warn('收藏无法读取',error)
  return []
 }
 return Array.isArray(ids)?ids.filter(Number.isSafeInteger):[]
}
function favorite(id){
 const ids=new Set(savedLots())
 if(ids.has(id))ids.delete(id)
 else ids.add(id)
 try{localStorage.setItem(savedKey(),JSON.stringify([...ids]))}
 catch(error){
  if(!['SecurityError','QuotaExceededError'].includes(error.name))throw error
  return toast('浏览器未允许保存收藏，请检查存储设置')
 }
 render(true)
 toast(ids.has(id)?'已收藏，作品再拍时可在本机查看':'已取消收藏')
}
function favoriteButton(l){
 const saved=savedLots().includes(l.id)
 return '<button class="save-art" aria-pressed="'+saved+'" onclick="favorite('+l.id+')">'+(saved?'♥ 已收藏':'♡ 收藏')+'</button>'
}
function paintingFacts(l){
 return [l.width+' × '+l.height+' cm',l.material,l.year].filter(Boolean).map(esc).join(' · ')
}
function auctionLabel(l){
 if(l.status==='live'&&extended.get(l.id)===l.end)return (l.leading?'你正在领先 · ':l.mine.length?'已被超价 · ':'')+'新出价延时至 '+date(l.end)
 if(l.status==='live'){
  if(l.leading)return '你正在领先'
  if(l.mine.length)return '已被超价'
  return l.count?l.count+' 次出价':'尚无人出价'
 }
 return statusText[l.status]||'开放预览'
}
function reminderButton(l){
 if(state.host)return ''
 if(!user)return btn('登录后设置提醒','enter(null)')
 const on=(state.subscriptions||[]).includes(l.id)
 if(!state.mailReady&&!on)return '<small>邮件提醒未启用 · 收藏后可在本机接收站内提醒</small>'
 return btn(on?'关闭邮件提醒':'订阅超价、截拍和再拍邮件','subscribe('+l.id+','+!on+')','outline')
}
async function subscribe(id,enabled){
 if(enabled&&!confirm('将本作品的超价、临近截拍与重新上架提醒发送到 '+user.email+'？邮件可能延迟。'))return
 await send('subscribe',{lot:id,enabled})
 render(true)
 toast(enabled?'已订阅该作品':'已取消邮件提醒')
}
function showScale(id){
 const l=lot(id)
 const width=Math.max(300,l.width+30),height=Math.max(250,l.height+30)
 modal(`<h2>上墙尺寸参考</h2>
 <div class="scale-room" style="background-size:${5000/width}% 100%;aspect-ratio:${width}/${height}">
 <img alt="${esc(l.name)}" src="${esc(l.images[0])}" style="width:${l.width/width*100}%;height:${l.height/height*100}%">
 </div>
 <p>画作 ${l.width} × ${l.height} cm · 墙面 ${width} × ${height} cm</p>
 <small>按作品登记尺寸等比展示，灰色竖线每格 50 cm。画框以实拍为准。</small>`)
}
function handover(l){
 return '<section class="notice"><strong>成交与取画</strong><p>'+esc(l.pickup||'自提城市和时间待主办方确认，请在出价前核实。')+
 '</p>含税，免佣金。'+(state.shipping?'配送费用请于出价前核实。':'仅限自提。')+
 '成交后未满 24 小时且取画前主动取消，收取成交价的 10%。</section>'
}
function buyerCard(l){
 const href='#lot/'+l.id
 return `<article class="painting">
 <a href="${href}" class="cover">${pic(l,0,false)}</a>
 <div class="row">${info(l)}${favoriteButton(l)}</div>
 <small>${paintingFacts(l)}</small>${amount(l)}
 <div class="row"><em>${auctionLabel(l)}</em><a class="view-art" href="${href}">${l.status==='live'&&!state.host?'查看并出价':'查看作品'} ↗</a></div>
 </article>`
}
function tile(l,screen=false){
 return `<article>${pic(l)}${info(l)}${amount(l)}
 ${screen?'<div class="row">'+qr(l)+btn('单幅特写','feature('+l.id+')')+'</div>':'<a class="outline" href="#lot/'+l.id+'">查看作品 ↗</a>'}</article>`
}
function listRow(l,host=false){
 return `<div class="entry">${pic(l)}<div>${info(l)}<small>${esc(l.bids[0]?.name||'暂无出价')}</small></div>
 <b>${money(l.current)}</b><time data-time="${l.id}"></time>
 ${host?btn('投屏特写','project('+l.id+')','cta'):'<a class="cta" href="#lot/'+l.id+'">查看作品</a>'}</div>`
}
function bidRows(rows){
 return rows.map(b=>`<div class="row"><span>${esc(b.name)}</span><small>${date(b.stamp)}</small><span>${money(b.amount)}</span></div>`).join('')||'<p>等待第一笔出价</p>'
}
async function showBids(id,personal=false,before){
 if(!before)modal(info(lot(id))+'<h3>'+(personal?'个人记录':'全部出价')+'</h3><section id="bidHistory"></section>')
 const body=$('bidHistory')
 const result=await request('api',{op:'history',lot:id,personal,before})
 if(!box.open||body!==$('bidHistory'))return
 if(before&&body.dataset.cursor!==String(before))return
 body.dataset.cursor=String(result.before)
 body.querySelector('button')?.remove()
 body.insertAdjacentHTML('beforeend',bidRows(result.rows))
 if(result.before)body.insertAdjacentHTML('beforeend',btn('更早记录','showBids('+id+','+personal+','+result.before+')','outline'))
}
function bidButton(l){
 if(l.status==='live'&&!auctionReady())return '<button disabled class="cta">付款验证未配置 · 暂停出价</button>'
 return `<button class="cta" data-bid="${l.id}" onclick="bid(${l.id})">出价</button>`}
function zoom(id,j){
 const l=lot(id)
 modal(`<img class="zoom" src="${esc(l.images[j])}" onclick="box.close()">
 <div id="zoomBar">${esc(l.name)} · ${money(l.current)} <time data-time="${id}"></time>${route()==='screen'?'':bidButton(l)}</div>
 <button onclick="document.getElementById('zoomBar').hidden=!document.getElementById('zoomBar').hidden">显示 / 隐藏信息</button>`)
 tick()
}
function opening(){
 const action=state.host?'<div class="tools"><a href="#library">上传油画 →</a><a href="#setup">安排专场 →</a></div>':
  user?btn('查看我的竞价','location.hash=&quot;mine&quot;','outline'):btn('注册藏家账户','beforeLogin=null;auth(true)','cta')
 return `<div class="split" id="opening">
 <section><img src="/DT1945.jpg" alt="乔治·修拉的河岸风景"><small>封面选自大都会艺术博物馆公开馆藏 · 非本场拍品</small></section>
 <aside><small>RIVE　/　OIL PAINTINGS</small><h1>油画专场</h1><p>主办方正在准备本场作品。开放预览后，你可以在这里查看画作细节、起拍价和竞价规则。</p>
 <p>以加元逐幅竞价，作品独立计时。最后三分钟有新出价时，该幅作品重新计时三分钟。</p>
 ${action}</aside></div>`
}
function pendingArtworks(){
 if(!state.host)return ''
 const pending=state.library.filter(l=>!l.archived&&!lot(l.id)).reverse()
 if(!pending.length)return ''
 const hint={live:'确认追加后立即开拍，每幅作品独立计时。',ended:'选择作品建立新场次。'}
 return '<h2>待加入本场 · 仅管理员可见</h2><p>'+(hint[state.stage]||'加入本场后，核对价格并点击「开放预览」，买家就能看到作品。')+'</p>'+pending.map(l=>`<div class="entry">
 <img src="${esc(l.images[0])}" alt=""><div>${info(l)}</div><b>${money(l.price)}</b>
 ${saleAction(l)}</div>`).join('')
}
function gallery(){
 if(!state.lots.length)return opening()
 const saved=savedLots()
 const filters={all:'全部作品',live:'仅竞价中',saved:'已收藏',mine:'我参与的'}
 const items=state.lots.filter(l=>galleryFilter==='all'||galleryFilter==='live'&&l.status==='live'||
  galleryFilter==='saved'&&saved.includes(l.id)||galleryFilter==='mine'&&l.mine.length)
 const last=lot(sessionStorage.getItem('rive.last'))
 const resume=last&&state.lots.includes(last)?'<a href="#lot/'+last.id+'">继续看《'+esc(last.name)+'》 →</a>':''
 return `<div class="row"><div><small>RIVE　 /　 OIL PAINTINGS　 /　 CAD</small><h1>${esc(state.title)}</h1></div>
 <div><em>● ${stage[state.stage]}</em>　${state.lots.length} 件作品<br><small>含税自提　·　免佣金　·　免保证金</small></div></div>
 <div class="tools filters">${Object.entries(filters).map(([key,label])=>btn(label,'filterLots(&quot;'+key+'&quot;)',galleryFilter===key?'on':'')).join('')}<a href="#list">竞价表 ↗</a>${resume}</div>
 ${state.stage==='ended'?'<p class="notice">本场已结束 · 收藏流拍作品，重新上架时可在「已收藏」中查看。</p>':''}
 ${items.length?'<div class="grid collection">'+items.map(buyerCard).join('')+'</div>':'<p>当前筛选没有作品。</p>'+btn('查看全部作品','filterLots(&quot;all&quot;)','outline')}`
}
function filterLots(flag){galleryFilter=flag;render(true)}
function detail(l,screen=false){
 if(!l)return '<h2>该作品已移出或尚未开放</h2><a href="#">返回本场 →</a>'
 if(!screen)sessionStorage.setItem('rive.last',l.id)
 const index=screen?(state.screen.item?state.screen.image-1:0):currentImage
 const j=Math.min(index,l.images.length-1)
 return `<div class="split"><section>${pic(l,j)}
 ${screen?'':`<div class="tools">${l.images.map((src,n)=>btn('<img class="thumb" src="'+esc(src)+'" alt="细节 '+(n+1)+'">','photoIndex('+n+')',n===j?'on':'')).join('')}${btn('放大看画','zoom('+l.id+','+j+')')}${btn('上墙尺寸','showScale('+l.id+')')}</div>`}</section>
 <aside>${info(l)}
 ${screen?'':`<div class="row">${favoriteButton(l)}${l.link?'<a href="'+esc(l.link)+'" target="_blank" rel="noopener noreferrer">画家介绍 ↗</a>':''}</div>
 <p>${paintingFacts(l)}</p>
 ${[['画框',l.frame],['签名',l.signature],['品相',l.condition]].filter(pair=>pair[1]).map(([key,value])=>'<p>'+key+' · '+esc(value)+'</p>').join('')}
 ${l.video?'<a href="'+esc(l.video)+'" target="_blank" rel="noopener noreferrer">观看笔触视频 ↗</a>':''}`}
 ${screen?amount(l)+qr(l):`<div class="offer-bar">${amount(l)}
 <small>${l.status==='live'?'最低可出 '+money(l.minimum):auctionLabel(l)}</small>${bidButton(l)}</div>${reminderButton(l)}${handover(l)}`}

 <details open><summary>出价记录（${l.count}）</summary>${bidRows(l.bids)}${screen?'':btn('全部记录','showBids('+l.id+')')}</details>
 ${screen?'':`<details><summary>作品资料及画家</summary><p>${esc(l.description)}</p>${esc(l.bio)}
</details>
 <details><summary>竞价规则</summary>每幅独立计时，最后 3 分钟有效出价后该画重新计时 3 分钟。主办方可提前结束全场。出价不可撤回。建议价为现价增加 10% 向上取整且满足最低加价。中标按含税成交价立即扣款，自提免佣金。</details>`}
 </aside></div>`
}
function photoIndex(i){currentImage=i;render(true)}
function bid(id){
 if(!user)return enter(()=>bid(id))
 const l=lot(id)
 if(!l||l.status!=='live'||!remaining(l)||!connected||l.leading)return toast('请核对当前竞价状态')
 if(state.host)return toast('主办方不能参与竞拍')
 if(!auctionReady())return toast(paymentNotice())
 if(!state.method)return payment(id)
 if(state.until>now()||state.orders.some(o=>['failed','late'].includes(o.status)))return modal('暂停新出价，请查看账户与订单。<a href="#orders" onclick="box.close()">我的订单</a>')
 modal(`${pic(l)}${info(l)}<time data-time="${id}"></time>
 <div id="minimum"></div><div id="priceChanged" role="alert" hidden></div><label>出价金额 CAD<input id="offer" inputmode="numeric" required type="number" value="${l.suggested}" max="999999999" oninput="quote()"></label>
 <div class="tools">${btn('使用最低价','useAmount(false)')}${btn('更新建议价','useAmount(true)')}</div>
 ${handover(l)}<p id="terms"></p><button id="confirmBid" data-id="${id}" class="cta" onclick="submitOffer()"></button>`)
 $('confirmBid').dataset.count=l.count
 tick()
}
function useAmount(suggested){
 const l=lot($('confirmBid').dataset.id)
 $('offer').value=suggested?l.suggested:l.minimum
 quote()
}
function quote(){
 const button=$('confirmBid'),l=lot(button.dataset.id),input=$('offer'),n=input.valueAsNumber
 const changed=Number(button.dataset.count)!==l.count
 $('priceChanged').hidden=!changed
 $('priceChanged').textContent=changed?'当前价格已更新，请核对后重新确认。':''
 input.min=l.minimum
 $('minimum').textContent='当前 '+money(l.current)+' · 最低可出 '+money(l.minimum)
 button.disabled=!connected||!remaining(l)||l.status!=='live'||l.leading||!input.checkValidity()||!!pending
 $('terms').textContent=!connected?'离线中，暂停提交':pending?'正在核对上一笔出价':l.leading?'你正在领先':!remaining(l)?'已截拍':!input.checkValidity()?'请填写达到最低要求的整数金额':
 '中标立即扣取 '+money(n)+' · 测试方式 '+state.method+'。取画前且成交后未满 24 小时主动取消，收取 '+money(n/10)+'，原路退回 '+money(n*.9)+'。'
 button.textContent=(changed?'按新价格确认出价 ':'确认出价 ')+(n?money(n):'')
}
async function submitOffer(){
 if(pending||$('confirmBid').disabled)return
 const reviewed=$('confirmBid').dataset.count
 if(refreshing)await refreshing
 if(!$('confirmBid')||!lot($('confirmBid').dataset.id))return toast('该作品已移出')
 if(reviewed!==String(lot($('confirmBid').dataset.id).count)){
  $('confirmBid').dataset.count=lot($('confirmBid').dataset.id)?.count
  quote()
  return toast('价格已变化，请重新核对')
 }
 if(!connected||busy||!$('confirmBid')||$('confirmBid').disabled)return toast('竞价状态已更新，请重新确认')
 const id=+$('confirmBid').dataset.id
 pending={lot:id,expectedCount:Number(reviewed),amount:$('offer').valueAsNumber,request:crypto.randomUUID()}
 // Persist the receipt before transport so a refresh cannot lose an in-flight request.
 sessionStorage.setItem('checkBid',JSON.stringify({...pending,email:user.email}))
 quote()
 try{
  await send('bid',pending)
  toast('已接受出价 · '+money(pending.amount))
 }catch(error){
  if(!connected){
   $('offline').textContent='未收到出价回执，重连后按原编号核对，请勿重复出价。'
   return
  }
  report(error)
 }finally{
  if(connected){sessionStorage.removeItem('checkBid');pending=null}
  if($('confirmBid'))quote()
 }
}
function myBids(){
 const items=state.lots.filter(l=>l.mine.length)
 return '<h1>我的竞价</h1><a href="#orders">查看我的订单 ↗</a>'+ (items.map(l=>listRow(l)+'<p>'+ (l.status==='sold'?(l.leading?'你已中标':'已结束'):l.leading?'你正在领先':'已被超价')+' · 最近出价 '+l.mine.map(b=>money(b.amount)+' '+date(b.stamp)).join(' / ')+btn('个人记录','showBids('+l.id+',true)')+'</p>').join('')||'<p>暂无记录。</p>')
}
