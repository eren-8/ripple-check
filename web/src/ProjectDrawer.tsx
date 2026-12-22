import {CodeBlock} from '@astryxdesign/core/CodeBlock';
import {Collapsible} from '@astryxdesign/core/Collapsible';
import {Drawer, DrawerHeader} from '@astryxdesign/core/Drawer';
import {Heading} from '@astryxdesign/core/Heading';
import {Link} from '@astryxdesign/core/Link';
import {VStack} from '@astryxdesign/core/Stack';
import {Text} from '@astryxdesign/core/Text';
import {capitalize, type Failure, groupFailures, plural, type Project, STATUS} from './data';

const SHOWN = 20;

function Cause({group}: {group: Failure[]}) {
  const {blame, message, text} = group[0];
  return (
    <VStack gap={2}>
      <Heading level={3} wordBreak="break-word">
        {blame ? `${blame.symbol} was ${blame.kind}` : 'Cause not identified'}
      </Heading>
      {blame && (
        <Text color="secondary" wordBreak="break-word">
          Likely cause, {blame.confidence} confidence: {blame.reason}. See {blame.file}, line {blame.line}.
        </Text>
      )}
      <CodeBlock code={message.slice(0, 900)} isWrapped width="100%" size="sm" hasLanguageLabel={false} />
      <Collapsible trigger={<Text>{plural(group.length, 'affected test')}</Text>} defaultIsOpen={false}>
        <VStack gap={1}>
          {group.slice(0, SHOWN).map(f => (
            <Text key={f.id} type="code" display="block" wordBreak="break-all">{f.id}</Text>
          ))}
          {group.length > SHOWN && <Text color="secondary">and {group.length - SHOWN} more</Text>}
        </VStack>
      </Collapsible>
      {text && (
        <Collapsible trigger={<Text>Full error</Text>} defaultIsOpen={false}>
          <CodeBlock code={text} isWrapped width="100%" size="sm" hasLanguageLabel={false} maxHeight={420} />
        </Collapsible>
      )}
    </VStack>
  );
}

export function ProjectDrawer({project, onClose}: {project: Project | undefined; onClose: () => void}) {
  return (
    <Drawer isOpen={!!project} onOpenChange={open => !open && onClose()} label={project?.name ?? 'Project'} width={600} padding={0}>
      {project && (
        <>
          <VStack padding={4} paddingBlockEnd={0}>
            <DrawerHeader title={project.name} subtitle={STATUS[project.status].label} onOpenChange={onClose} />
          </VStack>
          <VStack gap={5} padding={4}>
          {project.reason && <Text>{capitalize(project.reason)}.</Text>}
          {groupFailures(project.failures).map(group => <Cause key={group[0].id} group={group} />)}
          {project.unconfirmed > 0 && <Text color="secondary">{plural(project.unconfirmed, 'more failure')} not rerun.</Text>}
          {project.flaky.length > 0 && <Text color="secondary">{plural(project.flaky.length, 'failure')} ignored as flaky.</Text>}
          {project.detail && (
            <Collapsible trigger={<Text>Output</Text>} defaultIsOpen={project.status === 'skipped'}>
              <CodeBlock code={project.detail} isWrapped width="100%" size="sm" hasLanguageLabel={false} maxHeight={420} />
            </Collapsible>
          )}
          {project.notes.length > 0 && (
            <Collapsible trigger={<Text>How it was set up</Text>} defaultIsOpen={false}>
              <VStack gap={1}>{project.notes.map(n => <Text key={n} display="block" wordBreak="break-word">{n}</Text>)}</VStack>
            </Collapsible>
          )}
          <Link href={project.repo} isExternalLink>Open repository{project.commit && ` (tested at ${project.commit.slice(0, 8)})`}</Link>
          </VStack>
        </>
      )}
    </Drawer>
  );
}
