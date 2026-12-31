"""Audit a completed OpenD capture by reading every gzip stream."""
import argparse
from array import array
from collections import Counter
import csv
import gzip
import json
import math
from pathlib import Path
from ducker.recording.capture import NS, SEGMENT, utc
from ducker.paths import data_path


def percentile(values, fraction):
    if not values:
        return None
    return sorted(values)[math.ceil(len(values)*fraction)-1]


def records(path, symbol, channel):
    for file in sorted(data_path(path).glob(f"{symbol}.{channel}.*.jsonl.gz")):
        with gzip.open(file,"rb") as reader:
            for line in reader:
                yield json.loads(line)


def analyze(path):
    path = data_path(path)
    meta = json.loads((path/"session.json").read_text(encoding="utf-8"))
    if meta["status"] not in ("complete","interrupted") or any(path.glob("*.part")):
        raise ValueError("Capture is unfinished. Wait until all segments are closed.")
    seconds = meta["duration_ns"]/NS
    if seconds <= 0:
        raise ValueError("No time window")
    issues = list(meta["errors"])
    result = dict(start=meta["start_utc"],end=meta["stop_utc"],seconds=seconds,
                  status=meta["status"],issues=issues,streams={},queue_peak=meta["queue_peak"])
    bins = {}
    offsets = array("Q")
    compressed = raw = 0
    if meta["status"]!="complete":
        issues.append("incomplete window")
    for code in meta["symbols"]:
        sequences = set()
        for kind in ("book","ticker"):
            key = code+"."+kind
            counts = Counter()
            trade_types = Counter()
            arrivals = []
            sides = []
            sizes = []
            previous = None
            by_second = bins[key] = [0]*math.ceil(seconds)
            if kind=="ticker":
                trades = bins[code+".trades"] = [0]*math.ceil(seconds)
            for file in sorted(path.glob(key+".*.jsonl.gz")):
                index = int(file.name.split(".")[-3])
                counts["bytes"] += file.stat().st_size
                with gzip.open(file,"rb") as reader:
                    for line in reader:
                        row = json.loads(line)
                        offset = row["offset_ns"]
                        if (not 0<=offset<meta["duration_ns"] or row["symbol"]!=code or
                                row["kind"]!=kind or offset//SEGMENT!=index or
                                (arrivals and offset< arrivals[-1])):
                            raise ValueError(f"Wrong time, segment, symbol or channel in {file}")
                        counts["raw_bytes"] += len(line)
                        second = offset//NS
                        by_second[second]+=1
                        arrivals.append(offset)
                        offsets.append(offset)
                        if kind=="book":
                            book = row["bid"],row["ask"]
                            for side,levels in zip(("bid","ask"), book):
                                if (len(levels)!=min(row[side+"_depth"],meta["depth"]) or
                                        not all(p>0 and q>0 for p,q,_ in levels) or
                                        levels!=sorted(levels,key=lambda r:r[0],reverse=side=="bid")):
                                    raise ValueError(f"Malformed {side} levels in {file}")
                            sides.append(min(map(len,book)))
                            if sides[-1]:
                                bid,ask=book[0][0][0],book[1][0][0]
                                counts["locked"] += bid==ask
                                counts["crossed"] += bid>ask
                            counts["full"] += sides[-1]==meta["depth"]
                            counts["unchanged"] += previous==book
                            previous=book
                        else:
                            sizes.append(len(row["trades"]))
                            for trade in row["trades"]:
                                label=trade.get("push_data_type") or "unknown"
                                trade_types[label]+=1
                                if label!="REALTIME":
                                    continue
                                seq=trade.get("sequence")
                                if not seq or seq=="0":
                                    counts["no_sequence"]+=1
                                elif seq in sequences:
                                    counts["duplicates"]+=1
                                    continue
                                else:
                                    sequences.add(seq)
                                trades[second]+=1
            n=len(arrivals)
            gaps = [(b-a)/1e6 for a,b in zip(arrivals,arrivals[1:])]
            if n!=meta["callbacks"].get(key,0) or counts["raw_bytes"]!=meta["raw_bytes"].get(key,0):
                issues.append(key+" callback/byte mismatch")
            stream = dict(callbacks=n,hz=n/seconds,peak=max(by_second),p50_ms=percentile(gaps,.5),
                          p95_ms=percentile(gaps,.95),max_gap_ms=max(gaps,default=None),
                          bytes=counts["bytes"],raw_bytes=counts["raw_bytes"])
            if not n:
                issues.append(key+" no events")
            if kind=="book":
                stream.update(full=counts["full"],minimum_depth=min(sides,default=0),
                              unchanged=counts["unchanged"],locked=counts["locked"],
                              crossed=counts["crossed"])
            else:
                if sum(sizes)!=meta["trades"].get(code,0):
                    issues.append(key+" trade mismatch")
                stream.update(push_types=trade_types,trade_rows=sum(sizes),max_batch=max(sizes,default=0),
                              realtime_trades=sum(trades),trades_per_s=sum(trades)/seconds,
                              peak_trades=max(trades),duplicates=counts["duplicates"],
                              no_sequence=counts["no_sequence"])
            compressed+=counts["bytes"]
            raw+=counts["raw_bytes"]
            result["streams"][key]=stream
    if compressed!=sum(f.stat().st_size for f in path.glob("*.jsonl.gz")):
        issues.append("unaccounted segment")
    # A shared idle interval is observable locally. It cannot by itself
    # distinguish market inactivity from feed batching or transport delays.
    last = 0
    biggest = (0,0)
    for stamp in sorted(offsets):
        biggest=max(biggest,(stamp-last,last))
        last=stamp
    biggest=max(biggest,(meta["duration_ns"]-last,last))
    result.update(max_silence_ms=biggest[0]/1e6, silence_start_s=biggest[1]/NS)
    result.update(bytes=compressed,raw_bytes=raw,bytes_per_hour=compressed*3600/seconds,
                  bytes_per_6_5h=compressed*23400/seconds,
                  peak_trades_per_s=max(sum(v[i] for k,v in bins.items() if k.endswith(".trades"))
                                        for i in range(math.ceil(seconds))))
    with (path/"per_second.csv").open("w",encoding="utf-8",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["second","start_utc",*bins])
        for i in range(math.ceil(seconds)):
            writer.writerow([i,utc(meta["start_ns"]+NS*i),*(v[i] for v in bins.values())])
    (path/"stats.json").write_text(json.dumps(result,indent=2),encoding="utf-8")
    template=Path(__file__).with_name("push_report.html").read_text(encoding="utf-8")
    payload=json.dumps(dict(stats=result,bins=bins,stocks=meta["symbols"])).replace("<",r"\u003c")
    (path/"report.html").write_text(template.replace("PUSH_DATA",payload),encoding="utf-8")
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path",type=Path)
    stats=analyze(parser.parse_args().path)
    print(json.dumps(stats,indent=2))
    raise SystemExit(int(bool(stats["issues"])))
