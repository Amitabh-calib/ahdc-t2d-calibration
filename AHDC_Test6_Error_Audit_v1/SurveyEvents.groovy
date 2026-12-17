import org.jlab.jnp.hipo4.data.Bank
import org.jlab.jnp.hipo4.data.Event
import org.jlab.jnp.hipo4.io.HipoReader
import groovy.json.JsonOutput
import java.security.MessageDigest
import java.nio.ByteBuffer
import java.util.zip.GZIPOutputStream

/** Fresh streaming survey with one hash-index entry per distinct event payload. No reconstruction. */
class SurveyEvents {
    static final List<String> STATE = ['x','y','z','px','py','pz']
    static void require(boolean condition, String message) {
        if (!condition) throw new IllegalStateException(message)
    }
    static void add(Map target, String key, long amount=1L) {
        target[key] = (target.containsKey(key) ? ((Number)target[key]).longValue() : 0L) + amount
    }
    static Number number(Bank bank, String name, int row) {
        switch (bank.schema.getType(name)) {
            case 1: return bank.getByte(name,row)
            case 2: return bank.getShort(name,row)
            case 3: return bank.getInt(name,row)
            case 4: return bank.getFloat(name,row)
            case 5: return bank.getDouble(name,row)
            case 8: return bank.getLong(name,row)
            default: throw new IllegalStateException('Unsupported numeric type '+bank.schema.name+'.'+name)
        }
    }
    static BufferedWriter compressed(File folder, String name, String header) {
        File file=new File(folder,name)
        require(file.createNewFile(),'Refusing existing output '+file)
        def writer=new BufferedWriter(new OutputStreamWriter(new GZIPOutputStream(new FileOutputStream(file)), 'UTF-8'))
        writer.write(header);writer.newLine()
        return writer
    }
    static String text(Object value) {
        value==null ? '' : value.toString().replace('\t',' ').replace('\n',' ').replace('\r',' ')
    }
    static void row(Writer writer, List values) {
        writer.write(values.collect{ text(it) }.join('\t'));writer.write('\n')
    }
    static void json(File folder, String name, Map value) {
        File f=new File(folder,name)
        require(f.createNewFile(),'Refusing existing output '+f)
        f.setText(JsonOutput.prettyPrint(JsonOutput.toJson(value))+'\n','UTF-8')
    }
    static Map scan(File input, String requested, File output) {
        input=input.canonicalFile
        require(input.isFile() && input.canRead(),'Input is not a readable file: '+input)
        long inputBytes=input.length(), inputMtime=input.lastModified()
        long begun=System.nanoTime(), eventsRead=0L, total=0L, limit=0L
        Map bankStats=[:], fieldStats=[:], trackStats=[:], runCounts=[:], tagCounts=[:], structureCounts=[:]
        long eventsWithNonfinite=0L, nonfiniteCells=0L
        MessageDigest digest=MessageDigest.getInstance('SHA-256')
        MessageDigest eventDigest=MessageDigest.getInstance('SHA-256')
        Map<String,Object> firstByHash=new HashMap<String,Object>()
        long identicalCopies=0L, hashCandidateComparisons=0L, hashCollisionDistinctPayloads=0L
        HipoReader reader=new HipoReader()
        HipoReader comparisonReader=null
        List<Writer> openWriters=[]
        Map dictionary=[:]
        try {
            reader.open(input.path)
            total=reader.getEventCount()
            limit=requested.equalsIgnoreCase('ALL') ? total : Long.parseLong(requested)
            require(limit>0L && limit<=total,'Requested '+requested+' events; file actually contains '+total)
            def factory=reader.getSchemaFactory()
            List schemas=factory.getSchemaList().sort{ a,b -> a.name<=>b.name }
            List<Map> definitions=[]
            for (def schema:schemas) {
                List<Map> fields=[]
                for (int k=0;k<schema.elements;k++) {
                    String name=schema.getElementName(k)
                    fields.add([name:name,type:schema.getType(name)])
                }
                dictionary[schema.name]=[group:schema.group,item:schema.item,fields:fields]
                List<String> floats=fields.findAll{it.type in [4,5]}.collect{it.name}
                definitions.add([name:schema.name,schema:schema,bank:new Bank(schema),floats:floats])
                bankStats[schema.name]=[events_present:0L,rows:0L,max_rows_per_event:0L,float_fields:floats]
                for (String field:floats) fieldStats[schema.name+'.'+field]=[
                    rows:0L,finite_zero:0L,finite_nonzero:0L,nan:0L,positive_infinity:0L,negative_infinity:0L]
            }
            def nf=compressed(output,'Nonfinite_Fields.tsv.gz',
                'source_ordinal_0based\tsource_event_1based\trun\tevent\ttimestamp\tbank\trow_0based\tfield\tvalue')
            openWriters.add(nf)
            def affected=compressed(output,'Affected_Events.tsv.gz',
                'source_ordinal_0based\tsource_event_1based\trun\tevent\ttimestamp\tnonfinite_cells\trows_with_nonfinite\tbanks_with_nonfinite')
            openWriters.add(affected)
            def states=compressed(output,'Track_State_Observations.tsv.gz',
                'source_ordinal_0based\tsource_event_1based\trun\tevent\ttimestamp\tbank\trow_0based\ttrackid\tnonfinite_state_fields\tchi2_nonfinite\tpath_zero')
            openWriters.add(states)
            def structural=compressed(output,'Structure_Observations.tsv.gz',
                'source_ordinal_0based\tsource_event_1based\trun\tevent\ttimestamp\tobservation\tbank\trow_0based\tidentifier\tdetail')
            openWriters.add(structural)
            def duplicates=compressed(output,'Identical_Event_Payloads.tsv.gz',
                'source_ordinal_0based\tfirst_identical_ordinal_0based\tpayload_bytes\tsha256\tverified_by_full_payload_comparison')
            openWriters.add(duplicates)
            Event event=new Event()
            Event earlier=new Event()
            println 'FRESH INPUT AUDIT: '+limit+' / '+total+' events; '+schemas.size()+' dictionary banks; all their floating fields'
            for (long ordinal=0L;ordinal<limit;ordinal++) {
                require(reader.hasNext(),'Premature end before source ordinal '+ordinal)
                reader.nextEvent(event)
                ByteBuffer buffer=event.getEventBuffer().duplicate()
                buffer.position(0);buffer.limit(event.getEventBufferSize());digest.update(buffer)
                buffer.position(0);eventDigest.update(buffer)
                String eventHash=eventDigest.digest().encodeHex().toString()
                Object remembered=firstByHash.get(eventHash)
                if (remembered==null) firstByHash.put(eventHash,ordinal)
                else {
                    if (comparisonReader==null) {comparisonReader=new HipoReader();comparisonReader.open(input.path)}
                    List<Long> candidates=remembered instanceof List ? (List<Long>)remembered : [((Number)remembered).longValue()]
                    Long equalTo=null
                    for (long candidate:candidates) {
                        comparisonReader.getEvent(earlier,(int)candidate)
                        hashCandidateComparisons++
                        if (earlier.getEventBufferSize()==event.getEventBufferSize()) {
                            ByteBuffer left=event.getEventBuffer().duplicate(),right=earlier.getEventBuffer().duplicate()
                            left.position(0);left.limit(event.getEventBufferSize())
                            right.position(0);right.limit(earlier.getEventBufferSize())
                            if (left.mismatch(right)==-1) {equalTo=candidate;break}
                        }
                    }
                    if (equalTo!=null) {
                        identicalCopies++
                        row(duplicates,[ordinal,equalTo,event.getEventBufferSize(),eventHash,true])
                    } else {
                        hashCollisionDistinctPayloads++
                        List<Long> extended=new ArrayList<Long>(candidates);extended.add(ordinal)
                        firstByHash.put(eventHash,extended)
                    }
                }
                add(tagCounts,event.getEventTag().toString())
                Map<String,Bank> present=[:]
                for (Map definition:definitions) {
                    if (event.hasBank(definition.schema)) {
                        event.read((Bank)definition.bank)
                        present[definition.name]=(Bank)definition.bank
                    }
                }
                Bank run=present['RUN::config']
                List context=[ordinal,ordinal+1L,null,null,null]
                if (run!=null && run.rows==1) {
                    int position=2
                    for (String name:['run','event','timestamp']) {
                        if (run.schema.hasEntry(name)) context[position]=number(run,name,0)
                        position++
                    }
                    if (context[2]!=null) add(runCounts,context[2].toString())
                } else {
                    add(structureCounts,'RUN_config_rows_not_one')
                    row(structural,context+['RUN_config_rows_not_one','RUN::config',null,null,run==null?'bank absent':'rows='+run.rows])
                }
                long eventCells=0L,eventRows=0L
                Set<String> affectedBanks=new TreeSet<String>()
                Map<String,Set<Integer>> ids=[:]
                Map<String,Map<Integer,Integer>> idRows=[:]
                for (Map definition:definitions) {
                    String bankName=definition.name
                    Bank bank=present[bankName]
                    if (bank==null) continue
                    Map bs=bankStats[bankName]
                    bs.events_present++;bs.rows+=bank.rows
                    bs.max_rows_per_event=Math.max(((Number)bs.max_rows_per_event).longValue(),(long)bank.rows)
                    boolean track=bankName in ['AHDC::track','AHDC::kftrack']
                    boolean stateAvailable=track && STATE.every{bank.schema.hasEntry(it)}
                    boolean eventStateBad=false,eventAnyTrackBad=false
                    if (track) {
                        ids[bankName]=new HashSet<Integer>();idRows[bankName]=[:]
                        if (!trackStats.containsKey(bankName)) trackStats[bankName]=[
                            rows:0L,rows_with_complete_state:0L,rows_with_any_nonfinite_state:0L,
                            rows_with_all_six_state_fields_nonfinite:0L,rows_with_finite_state_and_nonfinite_chi2:0L,
                            rows_with_any_nonfinite_float:0L,events_with_any_nonfinite_state:0L,
                            events_with_any_nonfinite_float:0L]
                    }
                    for (int r=0;r<bank.rows;r++) {
                        boolean rowBad=false
                        for (String field:definition.floats) {
                            double value=number(bank,field,r).doubleValue()
                            Map fs=fieldStats[bankName+'.'+field];fs.rows++
                            if (Double.isFinite(value)) {
                                if (value==0.0d) fs.finite_zero++
                                else fs.finite_nonzero++
                            } else {
                                if (Double.isNaN(value)) fs.nan++
                                else if (value>0) fs.positive_infinity++
                                else fs.negative_infinity++
                                row(nf,context+[bankName,r,field,Double.toString(value)])
                                eventCells++;rowBad=true;affectedBanks.add(bankName)
                            }
                        }
                        if (rowBad) eventRows++
                        if (track) {
                            Map ts=trackStats[bankName];ts.rows++
                            if (rowBad) {ts.rows_with_any_nonfinite_float++;eventAnyTrackBad=true}
                            Integer id=null
                            if (bank.schema.hasEntry('trackid')) {
                                id=number(bank,'trackid',r).intValue()
                                if (!ids[bankName].add(id)) {
                                    add(structureCounts,'duplicate_trackid_in_'+bankName)
                                    row(structural,context+['duplicate_trackid',bankName,r,id,'duplicate within this event bank'])
                                }
                                idRows[bankName][id]=r
                            }
                            List<String> badState=[]
                            if (stateAvailable) {
                                ts.rows_with_complete_state++
                                badState=STATE.findAll{!Double.isFinite(number(bank,it,r).doubleValue())}
                                if (!badState.empty) {ts.rows_with_any_nonfinite_state++;eventStateBad=true}
                                if (badState.size()==6) ts.rows_with_all_six_state_fields_nonfinite++
                            }
                            boolean badChi=bank.schema.hasEntry('chi2') && !Double.isFinite(number(bank,'chi2',r).doubleValue())
                            boolean pathZero=bank.schema.hasEntry('path') && number(bank,'path',r).doubleValue()==0.0d
                            if (stateAvailable && badState.empty && badChi) ts.rows_with_finite_state_and_nonfinite_chi2++
                            if (!badState.empty || badChi || pathZero)
                                row(states,context+[bankName,r,id,badState.join(','),badChi,pathZero])
                        }
                    }
                    if (track) {
                        if (eventStateBad) trackStats[bankName].events_with_any_nonfinite_state++
                        if (eventAnyTrackBad) trackStats[bankName].events_with_any_nonfinite_float++
                    }
                }
                Set<Integer> seedIds=ids['AHDC::track']?:Collections.emptySet()
                Set<Integer> kfIds=ids['AHDC::kftrack']?:Collections.emptySet()
                for (int id:seedIds) if (!kfIds.contains(id)) {
                    add(structureCounts,'seed_id_without_same_event_kf_id')
                    row(structural,context+['seed_id_without_same_event_kf_id','AHDC::track',idRows['AHDC::track'][id],id,
                        present.containsKey('AHDC::kftrack')?'KF bank present':'KF bank absent'])
                }
                for (int id:kfIds) if (!seedIds.contains(id)) {
                    add(structureCounts,'kf_id_without_same_event_seed_id')
                    row(structural,context+['kf_id_without_same_event_seed_id','AHDC::kftrack',idRows['AHDC::kftrack'][id],id,
                        present.containsKey('AHDC::track')?'seed bank present':'seed bank absent'])
                }
                if (eventCells>0L) {
                    eventsWithNonfinite++;nonfiniteCells+=eventCells
                    row(affected,context+[eventCells,eventRows,affectedBanks.join(',')])
                }
                eventsRead++
                if (eventsRead%10000L==0L || eventsRead==limit) {
                    println String.format(Locale.ROOT,'EVENT AUDIT %,d / %,d | %.1f s | %,d nonfinite cells',
                        eventsRead,limit,(System.nanoTime()-begun)/1e9,nonfiniteCells)
                    System.out.flush()
                }
            }
            require(eventsRead==limit,'Selected prefix was not fully read')
            require(input.length()==inputBytes && input.lastModified()==inputMtime,'Input size or modification time changed during survey')
        } finally {
            for (Writer writer:openWriters) writer.close()
            reader.close()
            if (comparisonReader!=null) comparisonReader.close()
        }
        Map result=[status:'INPUT_SCOPE_READ',input:input.path,input_bytes:inputBytes,input_mtime_ms:inputMtime,
            requested_scope:requested,available_events:total,selected_events:limit,events_read:eventsRead,
            ordinals:[first_inclusive:0L,last_exclusive:eventsRead],
            payload_sha256:digest.digest().encodeHex().toString(),
            digest_definition:'SHA256 of concatenated serialized native event payloads; not the HipoExact per-event-hash-lines protocol.',
            input_size_and_mtime_unchanged:true,input_full_file_before_after_hash_performed:false,
            events_with_any_nonfinite_float:eventsWithNonfinite,nonfinite_float_cells:nonfiniteCells,
            bank_summary:bankStats,float_field_summary:fieldStats,track_joint_summary:trackStats,
            run_counts:runCounts,event_tags:tagCounts,structure_observations:structureCounts,
            dictionary:dictionary,examples_truncated:false,
            identical_payload_check:[extra_identical_copies:identicalCopies,
                distinct_payloads:eventsRead-identicalCopies,hash_candidate_comparisons:hashCandidateComparisons,
                distinct_payload_hash_collisions:hashCollisionDistinctPayloads,
                equality:'Complete serialized native event payload equality, including event header and tags. SHA256 only selects candidates; every candidate copy is fully byte-compared.',
                limits:'Does not equate differently serialized or differently reconstructed records, or infer physical-event identity from an event number alone.',
                removed_events:0L],
            actions:[read_existing_input:true,reconstruction:false,fit_on_detector_data:false,
                t0_change:false,duplicate_removal:false,HIPO_output:false,previous_event_map:false],
            interpretation:'Stored observations, not automatic software-bug diagnoses. NaNs may have bank-specific meanings. This scan does not identify the original bank-producer version or the cause of a value.',
            limits:['Only schema-backed banks are field-decoded.','Finite but physically wrong values cannot all be recognized by a generic survey.',
                'No neural-network inference or full event reconstruction is performed.','No claim that all possible software bugs have been discovered.'],
            elapsed_seconds:(System.nanoTime()-begun)/1e9]
        json(output,'Input_Audit.json',result)
        return result
    }
}
