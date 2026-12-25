// 挂载真实业务组件和 API 客户端，替换 Next 路由外壳及展示组件。
const fs = require('node:fs')
const path = require('node:path')
const esbuild = require('esbuild')
const dir = path.resolve(__dirname, '../../upstream/learnhouse/apps/web/components/education')
const source = fs.readFileSync(path.join(dir, 'EducationApp.tsx'), 'utf8')
const shell = `
  import {createRoot} from 'react-dom/client'
  const parts = location.pathname.split('/').slice(2)
  const role = parts[0]
  const app = window.testGap ? <BankGap gap={window.testGap} course={window.course} studentId={4} reload={()=>{}}/>
    : parts[1] === 'learning'
    ? <LearningState role={role} course={window.course} studentId={2}/>
    : <Workspace role={role} session={{principal:{user_id:role==='student'?2:1}}}
        parts={parts} notify={()=>{}} courses={{data:{items:[window.course.course]}}}/>
  createRoot(document.getElementById('root')).render(app)
`
const mocks = {
  'next/navigation': 'export const usePathname=()=>location.pathname,useRouter=()=>({push:p=>location.assign(p),replace:p=>location.replace(p)})',
  'next/link': 'export default "a"',
  './ResearchPreview': 'export default ()=>null',
  '@/design': `import React from 'react'
    export const DashPage='main', Panel='section', StatusPill='span', Skeleton='div',
      StatCard='div', EmptyState='div', DashPageHeader=({title})=><h1>{title}</h1>,
      INPUT='', TEXTAREA='', buttonClass=()=>'',
      Button=({loading, disabled, children, type='button',onClick})=>
        <button disabled={disabled||loading} type={type} onClick={onClick}>{children}</button>,
      AIButton=Button`,
}
esbuild.build({
  stdin: {contents:source+shell, loader:'tsx',resolveDir:dir},
  bundle:true, outfile:process.argv[2], loader:{'.css':'empty'},
  nodePaths:require.resolve.paths('react'), define:{'process.env.NODE_ENV':'"production"'},
  plugins:[{name:'shell',setup(build){
    build.onResolve({filter:/.*/},args=>{
      if(args.path in mocks) return {path:args.path,namespace:'shell'}
    })
    build.onLoad({filter:/.*/,namespace:'shell'},args=>({contents:mocks[args.path],loader:'jsx',resolveDir:dir}))
  }}]
}).catch(()=>{process.exitCode=1})
