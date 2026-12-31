// Shared normalised event sequence for offline controls and extraction-only runs.
const content = text => [{type:'text',text}]
export async function drive(hooks, agent, turn, t, setPhase=()=>{}) {
    const {session}=agent
    const signal=new AbortController().signal
    const user={source:{kind:'user'},content:content(t.query)}
    const enter=async messages=>{
      setPhase(messages.length?'entry':'step')
      await hooks['agent/pre-step']({agent,turn,messages,modelSelection:{provider:'offline',model:'skip'},signal},
        async()=>({kind:'enter',messages}))
    }
    const send=(type,data)=>hooks['session/event'](session,{type,data:{turn,...data}})
    await enter([user])
    let prior=0
    for(const e of t.events) {
      const step=e.step
      if(e.kind!=='result' && prior && step!==prior) await enter([])
      prior=step
      if(e.kind==='answer') send('assistant/message',{step,message:{content:content(e.text)}})
      if(e.kind==='call') send('tool/call',{step,callId:e.id,name:e.tool,arguments:e.args})
      if(e.kind==='result') send('tool/result',{step,message:{toolCallId:e.id,isError:e.error,content:content(e.text)}})
    }
    setPhase('stop')
    await hooks['agent/turn-stopping']({agent,turn,signal})
    send('turn/end',{reason:{kind:'completed'}})
}
