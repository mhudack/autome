import { useEffect } from 'react'
import { useLocation } from 'react-router-dom'
import ReactMarkdown from 'react-markdown'
import { safeUrlTransform } from '../../lib/safeMarkdown'
import { useDemoAnswers } from '../api'
import { Failed, Loading, PageHead } from '../kit'

/**
 * Questions that need several sources at once, answered ahead of time.
 *
 * Static text from the server's fixtures: there is no question box and
 * nothing here can reach Claude (D-10). The answers still render through
 * safeUrlTransform like every other markdown in the app.
 */
export default function DemoAnswers() {
  const answers = useDemoAnswers()
  const { hash } = useLocation()

  useEffect(() => {
    if (!hash || !answers.data) return
    document.getElementById(hash.slice(1))?.scrollIntoView({ block: 'start' })
  }, [hash, answers.data])

  if (answers.isLoading) return <Loading />
  if (answers.isError || !answers.data) return <Failed />
  const { model_name: modelName, answers: list } = answers.data

  return (
    <div className="space-y-4 sm:space-y-6">
      <PageHead title="AI answers" state={`${list.length} questions · written ahead of time by ${modelName}`} />
      {list.map(a => (
        <section key={a.slug} id={a.slug}
          className="scroll-mt-28 bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-5">
          <h2 className="text-sm sm:text-base font-semibold">{a.question}</h2>
          <div className="mt-3 border-l-2 border-neutral-200 dark:border-neutral-800 pl-4">
            <div className="flex items-baseline justify-between gap-3 mb-2">
              <span className="text-[11px] uppercase tracking-[0.14em] font-semibold text-neutral-500 dark:text-neutral-400">Claude</span>
              <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 text-right">
                {a.sources.join(' · ')}
              </span>
            </div>
            <div className="prose-body diary-markdown">
              <ReactMarkdown urlTransform={safeUrlTransform}>{a.answer}</ReactMarkdown>
            </div>
          </div>
        </section>
      ))}
    </div>
  )
}
